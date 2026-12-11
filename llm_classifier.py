"""LLM 分类器：调用 OpenAI 兼容接口进行语义分类，失败时回退关键词分类

配置（环境变量）：
  LLM_BASE_URL   OpenAI 兼容接口地址，默认 https://api.cloudwise.ai/api/v1
  LLM_API_KEY    API Key，默认读取 ~/.pi/agent/auth.json 的 cloudwise-z
  LLM_MODEL      模型，默认 glm-5.3-flash
  CLASSIFY_MODE  llm(默认，LLM优先、失败回退关键词) / keyword(纯关键词)
  COMPANY_PROFILE 企业画像（指导价值评估用）

分类与指导价值评估可由 classify_and_guidance() 在一次请求内完成；
classify_llm / analyze_guidance 保留供 reclassify.py 等存量脚本单独使用。
"""
import json
import logging
import os
import re
import threading

import requests

from classifier import classify as keyword_classify

log = logging.getLogger("llm_classifier")

CATEGORIES = [
    "电价与市场交易",
    "碳市场与绿色低碳",
    "新能源与储能",
    "安全监管",
    "电网建设与运行",
    "煤电与电力保供",
    "产业与数字化",
    "政策法规与规划",
    "其他",
]

_CATEGORY_DEFS = """- 电价与市场交易：电价政策与改革、电力市场建设、现货/中长期/绿电交易、辅助服务、售电
- 碳市场与绿色低碳：碳排放权交易、绿证、双碳目标、节能降碳、绿色低碳转型、排污权
- 新能源与储能：风电、光伏、储能、氢能、可再生能源装机/并网/消纳、地热、动力电池
- 安全监管：电力安全生产、事故通报、隐患排查、应急演练、防汛防灾、网络与信息安全、大坝安全
- 电网建设与运行：电网工程、特高压、输变电、配电网、电力调度、供电服务、用电负荷
- 煤电与电力保供：煤电、火电、核电、水电、气电、煤炭与天然气供应、迎峰度夏/度冬电力保供
- 产业与数字化：能源数字化、人工智能应用、充换电基础设施、虚拟电厂、智能电网、装备制造
- 政策法规与规划：以通知/意见/办法/规划/批复等公文形式发布、且不属于上述具体主题的综合政策文件
- 其他：会议活动、人事、党建、调研座谈、外事会见等与上述主题均不明显相关的内容"""

_SYSTEM = f"""你是电力行业资讯分类助手。从以下分类中为新闻选择最合适的一个：

{_CATEGORY_DEFS}

规则：只输出分类名称本身，不要输出理由、标点或任何其他内容。"""

# 企业画像：用于评估政策对公司的指导价值（取自环境变量，构建 prompt 时读取以便测试注入）
DEFAULT_COMPANY_PROFILE = "电力行业软硬一体化解决方案提供商，以软件为主，硬件与外部厂家合作"
COMPANY_PROFILE = os.environ.get("COMPANY_PROFILE", DEFAULT_COMPANY_PROFILE)


def _guidance_rules(profile):
    return f"""你是企业战略分析助手。企业背景：{profile}。

请评估以下资讯/政策对该企业未来发展的指导价值。评级必须严格克制：

- 高（少数，一般不超过 15%）：满足以下任一条
  ① 新市场规则/强制建设要求，直接创造公司可参与的市场（如电力交易、调度、安全监测、碳管理软件系统的制度性需求）
  ② 含补贴、专项资金、试点示范申报等公司可行动的机会
  ③ 强制性合规要求/标准制修订，影响公司产品路线
- 中：行业趋势、数据发布、会议部署、领导调研等，有参考价值但无直接行动点
- 低：与公司业务基本无关（人事、党建、外事会见、无关领域）"""


def _guidance_system():
    profile = os.environ.get("COMPANY_PROFILE", DEFAULT_COMPANY_PROFILE)
    return _guidance_rules(profile) + """

输出格式（严格遵守两行）：
第一行：只输出 高 / 中 / 低 一个字
第二行：一句话理由（不超过 50 字，不要换行）"""


def _combined_system():
    profile = os.environ.get("COMPANY_PROFILE", DEFAULT_COMPANY_PROFILE)
    return f"""你是电力行业资讯分析助手，请同时完成两个任务。

【任务一：分类】从以下分类中为新闻选择最合适的一个：

{_CATEGORY_DEFS}

【任务二：指导价值评估】
{_guidance_rules(profile)}

输出格式（严格遵守，只输出一行 JSON，不要用 markdown 代码块包裹）：
{{"category": "<分类名称>", "guidance_level": "<高/中/低>", "guidance_reason": "<一句话理由，不超过50字>"}}
category 只能是上述 9 个分类之一；guidance_level 只能是 高 / 中 / 低 之一。"""


DEFAULT_BASE_URL = "https://api.cloudwise.ai/api/v1"
DEFAULT_MODEL = "glm-5.3-flash"
_cache = {}
_cache_lock = threading.Lock()
_consecutive_failures = 0
_state_lock = threading.Lock()
_CIRCUIT_BREAKER_LIMIT = 5  # 连续失败5次后熔断，本次进程内直接用关键词回退


def _circuit_open():
    with _state_lock:
        return _consecutive_failures >= _CIRCUIT_BREAKER_LIMIT


def _record_success():
    global _consecutive_failures
    with _state_lock:
        _consecutive_failures = 0


def _record_failure():
    global _consecutive_failures
    with _state_lock:
        _consecutive_failures += 1
        return _consecutive_failures


def _reset_state_for_tests():
    global _consecutive_failures
    with _state_lock:
        _consecutive_failures = 0
    with _cache_lock:
        _cache.clear()


def _load_key():
    key = os.environ.get("LLM_API_KEY")
    if key:
        return key
    try:
        with open(os.path.expanduser("~/.pi/agent/auth.json"), encoding="utf-8") as f:
            auth = json.load(f)
        return auth["cloudwise-z"]["key"]
    except Exception:
        return None


def _single_attempt(key, base_url, model, messages):
    """一次 LLM 请求，成功返回 content（可能为空串），失败返回 None"""
    try:
        r = requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": model,
                "messages": messages,
                "max_tokens": 2000,
                "reasoning_effort": "low",
                "temperature": 0,
            },
            timeout=60,
        )
    except Exception as e:
        log.warning("LLM 调用失败: %s", e)
        return None
    if r.status_code != 200:
        log.warning("LLM %s: %s", r.status_code, r.text[:120])
        return None
    try:
        return (r.json()["choices"][0]["message"].get("content") or "").strip()
    except Exception as e:
        log.warning("LLM 响应结构异常: %s", e)
        return None


def _llm_with_retries(messages, parse, retries=2):
    """带重试与熔断的调用：parse(content) 返回非 None 视为成功并重置熔断计数。

    无 Key 时返回 None 且不计失败（与原行为一致）；熔断打开时直接返回 None。
    """
    if _circuit_open():
        return None
    key = _load_key()
    if not key:
        log.warning("无 LLM_API_KEY，跳过 LLM 调用")
        return None
    base_url = os.environ.get("LLM_BASE_URL", DEFAULT_BASE_URL)
    model = os.environ.get("LLM_MODEL", DEFAULT_MODEL)
    for attempt in range(retries + 1):
        content = _single_attempt(key, base_url, model, messages)
        if content is None:
            continue
        result = parse(content)
        if result is not None:
            _record_success()
            return result
        log.warning("LLM 输出无法解析(第%d次): %r", attempt + 1, content[:80])
    failures = _record_failure()
    if failures == _CIRCUIT_BREAKER_LIMIT:
        log.warning("LLM 连续失败 %d 次，熔断并回退关键词分类", _CIRCUIT_BREAKER_LIMIT)
    return None


def _parse_category(content):
    best, best_pos = None, 10**9
    for cat in CATEGORIES:
        pos = content.find(cat)
        if 0 <= pos < best_pos:
            best, best_pos = cat, pos
    return best


def _parse_guidance(content):
    lines = [ln.strip().strip("*# ") for ln in content.splitlines() if ln.strip()]
    level = next((lv for lv in ("高", "中", "低")
                  if lines and lines[0].startswith(lv)), None)
    if not level:
        return None
    reason = lines[1] if len(lines) > 1 else ""
    reason = re.sub(r"^(理由|原因)[:：]\s*", "", reason)[:100]
    return level, reason


def _parse_combined(content):
    """解析合并调用的 JSON 输出，返回 (category, level, reason)；
    category/level 任一有效即视为成功，无一有效返回 None 触发重试。"""
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(content[start:end + 1])
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    cat = str(obj.get("category") or "").strip()
    if cat not in CATEGORIES:
        cat = _parse_category(cat)  # 容忍带后缀/前缀的杂糅输出
    level = str(obj.get("guidance_level") or obj.get("guidance") or "").strip()
    if level not in ("高", "中", "低"):
        level = next((lv for lv in ("高", "中", "低") if level.startswith(lv)), None)
    reason = re.sub(r"\s+", " ",
                    str(obj.get("guidance_reason") or obj.get("reason") or "")).strip()[:100]
    if cat is None and level is None:
        return None
    return cat, level, (reason if level else None)


def _user_prompt(title, text, limit):
    body = (text or "")[:limit]
    return f"标题：{title}\n正文：{body}" if body else f"标题：{title}"


def classify_llm(title: str, text: str = "", retries: int = 2):
    """调用 LLM 分类，返回分类名；失败返回 None"""
    messages = [{"role": "system", "content": _SYSTEM},
                {"role": "user", "content": _user_prompt(title, text, 600)}]
    return _llm_with_retries(messages, _parse_category, retries=retries)


def analyze_guidance(title: str, text: str = ""):
    """评估对企业的指导价值，返回 (level, reason)；失败返回 (None, None)"""
    messages = [{"role": "system", "content": _guidance_system()},
                {"role": "user", "content": _user_prompt(title, text, 800)}]
    result = _llm_with_retries(messages, _parse_guidance, retries=2)
    return result if result is not None else (None, None)


def analyze_all(title: str, text: str = ""):
    """一次请求同时完成分类与指导价值评估。

    返回 (category_or_None, level_or_None, reason_or_None)；
    任一字段可单独为 None 由调用方回退（如 category 回退关键词）。
    """
    messages = [{"role": "system", "content": _combined_system()},
                {"role": "user", "content": _user_prompt(title, text, 800)}]
    result = _llm_with_retries(messages, _parse_combined, retries=2)
    return result if result is not None else (None, None, None)


def classify_smart(title: str, text: str = "") -> str:
    """CLASSIFY_MODE=llm 时 LLM 优先，失败回退关键词；keyword 时纯关键词。

    仅缓存 LLM 成功结果：关键词回退若被缓存，进程内 LLM 恢复后仍会用旧结果。
    """
    if os.environ.get("CLASSIFY_MODE", "llm").lower() == "keyword":
        return keyword_classify(title, text)
    cache_key = (title or "") + "\0" + (text or "")[:200]
    with _cache_lock:
        cached = _cache.get(cache_key)
    if cached:
        return cached
    result = classify_llm(title, text)
    if not result:
        result = keyword_classify(title, text)
        log.info("LLM 失败，回退关键词: %s -> %s", (title or "")[:30], result)
        return result
    with _cache_lock:
        if len(_cache) > 5000:  # 防止长进程内无限增长
            _cache.clear()
        _cache[cache_key] = result
    return result


def classify_and_guidance(title: str, text: str = ""):
    """一次完成分类 + 指导价值评估，返回 (category, guidance_level, guidance_reason)。

    LLM 模式下单次合并请求完成两项任务，分类失败时单独回退关键词分类；
    keyword 模式下分类走关键词、指导价值仍走 LLM（保持原 _process_article 语义）。
    """
    if os.environ.get("CLASSIFY_MODE", "llm").lower() == "keyword":
        category = keyword_classify(title, text)
        level, reason = analyze_guidance(title, text)
        return category, level, reason
    category, level, reason = analyze_all(title, text)
    if not category:
        category = keyword_classify(title, text)
        log.info("LLM 分类失败，回退关键词: %s -> %s", (title or "")[:30], category)
    return category, level, reason
