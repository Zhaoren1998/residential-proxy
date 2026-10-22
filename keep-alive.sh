#!/bin/bash
#
# residential-proxy 保活脚本
# 用法:
#   ./keep-alive.sh start    # 后台启动保活守护
#   ./keep-alive.sh stop     # 停止保活守护与代理
#   ./keep-alive.sh status   # 查看状态
#   ./keep-alive.sh restart  # 重启
#
# 工作原理：
#   - 守护进程每 10s 检测 proxy_chain.py 进程 + 18888 端口
#   - 任一异常立即清理并重启
#   - 用 nohup + disown 让所有进程脱离父 shell，关终端不掉
#

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROXY_SCRIPT="$SCRIPT_DIR/proxy_chain.py"
LOG_DIR="$SCRIPT_DIR/logs"
PROXY_LOG="$LOG_DIR/proxy_chain.log"
KEEPALIVE_LOG="$LOG_DIR/keep-alive.log"
PROXY_PID_FILE="$SCRIPT_DIR/.proxy_chain.pid"
KEEPALIVE_PID_FILE="$SCRIPT_DIR/.keep-alive.pid"
PROXY_PORT=18888
CHECK_INTERVAL=10
PYTHON_BIN="${PYTHON_BIN:-/usr/bin/python3}"

mkdir -p "$LOG_DIR"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$KEEPALIVE_LOG"
}

is_running() {
    local pid="$1"
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}

port_listening() {
    lsof -ti:"$PROXY_PORT" > /dev/null 2>&1
}

# 启动 proxy_chain.py 本体（带 nohup + disown，脱离父 shell）
start_proxy() {
    # 先清理可能残留的端口占用和旧PID
    local stale
    stale=$(lsof -ti:"$PROXY_PORT" 2>/dev/null)
    if [ -n "$stale" ]; then
        echo "$stale" | xargs kill -9 2>/dev/null
        sleep 2  # 等待端口完全释放
    fi

    # 如果PID文件里的进程还活着，先杀掉
    local old_pid
    old_pid=$(cat "$PROXY_PID_FILE" 2>/dev/null)
    if [ -n "$old_pid" ] && kill -0 "$old_pid" 2>/dev/null; then
        kill -9 "$old_pid" 2>/dev/null
        sleep 1
    fi

    cd "$SCRIPT_DIR"
    nohup "$PYTHON_BIN" "$PROXY_SCRIPT" >> "$PROXY_LOG" 2>&1 < /dev/null &
    local pid=$!
    echo "$pid" > "$PROXY_PID_FILE"
    disown 2>/dev/null || true

    # 等端口起来
    local i=0
    while [ $i -lt 15 ]; do
        sleep 1
        i=$((i + 1))
        if port_listening; then
            log "[OK] proxy_chain.py 启动成功 (PID: $pid, 端口: $PROXY_PORT)"
            return 0
        fi
    done
    log "[ERROR] proxy_chain.py 启动超时 (PID: $pid)"
    return 1
}

# 守护循环：检测并重启
keepalive_loop() {
    log "============================================"
    log "keep-alive 守护启动 (间隔: ${CHECK_INTERVAL}s)"
    log "============================================"

    trap 'log "keep-alive 收到退出信号"; rm -f "$KEEPALIVE_PID_FILE"; exit 0' SIGINT SIGTERM

    while true; do
        local pid
        pid=$(cat "$PROXY_PID_FILE" 2>/dev/null)

        # 进程死 或 端口不监听 都重启
        if ! is_running "$pid" || ! port_listening; then
            if [ -n "$pid" ] && is_running "$pid"; then
                log "[WARN] 进程 $pid 还活着但端口不通，先 kill 再重启"
                kill -9 "$pid" 2>/dev/null
            else
                log "[WARN] proxy_chain.py 已停止，重启中..."
            fi
            start_proxy
        fi

        sleep "$CHECK_INTERVAL"
    done
}

cmd_start() {
    # 已在跑则跳过
    local kpid
    kpid=$(cat "$KEEPALIVE_PID_FILE" 2>/dev/null)
    if is_running "$kpid"; then
        echo "keep-alive 已在运行 (PID: $kpid)"
        return 0
    fi

    # 守护循环本身也用 nohup + disown 启动，关掉调用它的 shell 不影响
    nohup bash -c "$(declare -f log is_running port_listening start_proxy keepalive_loop); \
        SCRIPT_DIR='$SCRIPT_DIR' PROXY_SCRIPT='$PROXY_SCRIPT' LOG_DIR='$LOG_DIR' \
        PROXY_LOG='$PROXY_LOG' KEEPALIVE_LOG='$KEEPALIVE_LOG' \
        PROXY_PID_FILE='$PROXY_PID_FILE' KEEPALIVE_PID_FILE='$KEEPALIVE_PID_FILE' \
        PROXY_PORT='$PROXY_PORT' CHECK_INTERVAL='$CHECK_INTERVAL' PYTHON_BIN='$PYTHON_BIN' \
        keepalive_loop" >> "$KEEPALIVE_LOG" 2>&1 < /dev/null &
    local pid=$!
    echo "$pid" > "$KEEPALIVE_PID_FILE"
    disown 2>/dev/null || true

    sleep 1
    if is_running "$pid"; then
        echo "[OK] keep-alive 守护已启动 (PID: $pid)"
        echo "     日志: $KEEPALIVE_LOG"
    else
        echo "[ERROR] keep-alive 守护启动失败"
        return 1
    fi
}

cmd_stop() {
    local kpid
    kpid=$(cat "$KEEPALIVE_PID_FILE" 2>/dev/null)
    if is_running "$kpid"; then
        kill "$kpid" 2>/dev/null
        sleep 1
        is_running "$kpid" && kill -9 "$kpid" 2>/dev/null
        echo "[OK] keep-alive 守护已停止 (PID: $kpid)"
    else
        echo "keep-alive 守护未运行"
    fi
    rm -f "$KEEPALIVE_PID_FILE"

    local ppid
    ppid=$(cat "$PROXY_PID_FILE" 2>/dev/null)
    if is_running "$ppid"; then
        kill "$ppid" 2>/dev/null
        sleep 1
        is_running "$ppid" && kill -9 "$ppid" 2>/dev/null
        echo "[OK] proxy_chain.py 已停止 (PID: $ppid)"
    fi
    # 兜底清端口
    local stale
    stale=$(lsof -ti:"$PROXY_PORT" 2>/dev/null)
    [ -n "$stale" ] && echo "$stale" | xargs kill -9 2>/dev/null
    rm -f "$PROXY_PID_FILE"
}

cmd_status() {
    local kpid ppid
    kpid=$(cat "$KEEPALIVE_PID_FILE" 2>/dev/null)
    ppid=$(cat "$PROXY_PID_FILE" 2>/dev/null)

    if is_running "$kpid"; then
        echo "keep-alive 守护:  运行中 (PID: $kpid)"
    else
        echo "keep-alive 守护:  未运行"
    fi

    if is_running "$ppid" && port_listening; then
        echo "proxy_chain.py:   运行中 (PID: $ppid, 端口: $PROXY_PORT 监听中)"
    elif is_running "$ppid"; then
        echo "proxy_chain.py:   进程活但端口未监听 (PID: $ppid)"
    else
        echo "proxy_chain.py:   未运行"
    fi
}

case "${1:-status}" in
    start)   cmd_start ;;
    stop)    cmd_stop ;;
    restart) cmd_stop; sleep 1; cmd_start ;;
    status)  cmd_status ;;
    *)
        echo "用法: $0 {start|stop|restart|status}"
        exit 1
        ;;
esac
