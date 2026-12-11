#!/bin/bash
# 电力资讯聚合平台 · 一键启动（后台常驻，关闭终端不影响）
# 用法：./start.sh
cd "$(dirname "$0")"

PORT="${PORT:-12333}"
HOST="${HOST:-127.0.0.1}"  # 默认仅本机；局域网开放请 HOST=0.0.0.0（并设置 REFRESH_TOKEN）
PID_FILE=.server.pid
LOG_FILE=server.log

# 已在运行则直接提示
if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
  echo "✅ 服务已在运行中 (PID $(cat "$PID_FILE"))，无需重复启动"
else
  # 端口被其他进程占用（例如旧的只监听 localhost 的进程）
  if lsof -iTCP:$PORT -sTCP:LISTEN -P >/dev/null 2>&1; then
    echo "⚠️  端口 $PORT 已被占用，可能是旧的服务进程。请先执行 ./stop.sh 再启动。"
    exit 1
  fi
  echo "🚀 正在启动…"
  HOST="$HOST" PORT=$PORT nohup .venv/bin/python app.py >> "$LOG_FILE" 2>&1 &
  echo $! > "$PID_FILE"
  disown
  sleep 2
  if ! kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    echo "❌ 启动失败，请查看日志：tail -20 $LOG_FILE"
    rm -f "$PID_FILE"
    exit 1
  fi
  echo "✅ 启动成功 (PID $(cat "$PID_FILE"))，已转入后台，关闭终端不影响运行"
fi

echo ""
echo "   本机访问:   http://127.0.0.1:$PORT"
if [ "$HOST" = "0.0.0.0" ]; then
  IP=$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || hostname)
  echo "   局域网访问: http://$IP:$PORT   ← 把这个地址发给同事（请确认已设置 REFRESH_TOKEN）"
else
  echo "   局域网访问未开启（HOST=$HOST）；如需开放：HOST=0.0.0.0 REFRESH_TOKEN=你的令牌 ./start.sh"
fi
echo ""
echo "   查看日志:   tail -f $LOG_FILE"
echo "   停止服务:   ./stop.sh"
