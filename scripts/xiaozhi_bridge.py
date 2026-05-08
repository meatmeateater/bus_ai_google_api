"""
xiaozhi_bridge.py — 將 TaipeiBusAI-v2 MCP Server 接入小智 AI (xiaozhi.me)

使用方式：
  python scripts/xiaozhi_bridge.py

環境變數：
  XIAOZHI_TOKEN  小智平台的 WebSocket token（填入 .env）
"""

import asyncio
import logging
import os
import shlex
import sys

try:
    import websockets
except ImportError:
    print("[ERROR] 缺少 websockets 套件，請執行: pip install websockets")
    sys.exit(1)

from dotenv import load_dotenv

# 確保可以 import src.mcp_server
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
logger = logging.getLogger("xiaozhi_bridge")

WSS_BASE = "wss://api.xiaozhi.me/mcp/?token="
RECONNECT_DELAY = 5  # 秒


class XiaozhiBridge:
    def __init__(self, token: str, mcp_command: str, cwd: str):
        self.token = token
        self.mcp_command = mcp_command
        self.cwd = cwd
        self.wss_url = f"{WSS_BASE}{token}"

    # ------------------------------------------------------------------
    # 單次連線嘗試
    # ------------------------------------------------------------------
    async def _run_once(self):
        cmd_parts = shlex.split(self.mcp_command, posix=(os.name == "posix"))
        if not cmd_parts:
            logger.error("無效的 MCP 指令")
            sys.exit(1)

        logger.info(f"啟動 MCP Server subprocess: {self.mcp_command}")
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd_parts,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self.cwd,
            )
        except FileNotFoundError:
            logger.error(f"找不到指令 `{cmd_parts[0]}`，請確認 Python 路徑正確。")
            sys.exit(1)

        logger.info(f"MCP Server PID: {proc.pid}")

        async def _log_stderr():
            try:
                async for line in proc.stderr:
                    logger.info(f"[mcp-err] {line.decode('utf-8', errors='replace').rstrip()}")
            except Exception:
                pass

        stderr_task = asyncio.create_task(_log_stderr())

        logger.info("正在連接 xiaozhi.me WSS...")
        try:
            async with websockets.connect(
                self.wss_url,
                ping_interval=30,
                subprotocols=["mcp"],
            ) as ws:
                logger.info("✅ 成功連接 xiaozhi.me！等待小智 AI 呼叫工具...")

                async def wss_to_mcp():
                    """WSS 收到訊息 → 寫進 mcp_server stdin"""
                    async for msg in ws:
                        text = msg if isinstance(msg, str) else msg.decode()
                        logger.info(f"← [WSS→MCP] {text[:300]}")
                        if not text.endswith("\n"):
                            text += "\n"
                        proc.stdin.write(text.encode())
                        await proc.stdin.drain()

                async def mcp_to_wss():
                    """mcp_server stdout → 送回 WSS"""
                    while True:
                        line = await proc.stdout.readline()
                        if not line:
                            logger.warning("MCP Server stdout 已關閉")
                            break
                        text = line.decode("utf-8", errors="replace").rstrip()
                        if text:
                            logger.info(f"→ [MCP→WSS] {text[:300]}")
                            await ws.send(text)

                done, pending = await asyncio.wait(
                    [
                        asyncio.create_task(wss_to_mcp()),
                        asyncio.create_task(mcp_to_wss()),
                    ],
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for t in pending:
                    t.cancel()

        except Exception as e:
            logger.error(f"橋接錯誤: {e}", exc_info=True)
            raise  # 讓外層重連
        finally:
            stderr_task.cancel()
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=5)
                except asyncio.TimeoutError:
                    proc.kill()
            logger.info("MCP Server 子程序已關閉。")

    # ------------------------------------------------------------------
    # 帶重連的主迴圈
    # ------------------------------------------------------------------
    async def run(self):
        while True:
            try:
                await self._run_once()
            except SystemExit:
                raise  # 致命錯誤不重連
            except asyncio.CancelledError:
                raise  # 誧求取消不重連
            except Exception as e:
                logger.error(f"連線中斷: {e}，{RECONNECT_DELAY} 秒後重連...")
                await asyncio.sleep(RECONNECT_DELAY)


# ------------------------------------------------------------------
# 入口
# ------------------------------------------------------------------
def main():
    load_dotenv()

    token = os.getenv("XIAOZHI_TOKEN")
    if not token:
        logger.error("缺少 XIAOZHI_TOKEN，請在 .env 中設定後重試。")
        sys.exit(1)

    # Windows/Linux 皆可用 sys.executable 確保呼叫到正確的 Python
    mcp_command = f'"{sys.executable}" -m src.mcp_server'

    logger.info(f"MCP 指令: {mcp_command}")
    logger.info(f"工作目錄: {BASE_DIR}")

    try:
        asyncio.run(XiaozhiBridge(token=token, mcp_command=mcp_command, cwd=BASE_DIR).run())
    except KeyboardInterrupt:
        logger.info("使用者中斷，程式結束。")


if __name__ == "__main__":
    main()
