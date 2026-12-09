"""Smoke the actual localhost entry point using only Python's standard library."""
from contextlib import contextmanager
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener

@contextmanager
def run_app(cmd, base, opener):
    with subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            for _ in range(80):
                try:
                    with opener.open(base, timeout=0.3) as online:
                        if online.status == 200:
                            break
                except URLError:
                    pass
                if process.poll() is not None:
                    raise RuntimeError("本机服务启动失败。")
                time.sleep(0.05)
            else:
                raise RuntimeError("等待本机服务超时。")
            yield
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)

class HTTPTests(unittest.TestCase):
    def test_cli_http_flow_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            base=f"http://127.0.0.1:{port}/"
            cmd=[sys.executable,"-B",str(Path(__file__).resolve().with_name("app.py")),
                 "--demo","--db",str(Path(tmp)/"demo.sqlite3"),"--port",str(port)]
            opener=build_opener(ProxyHandler({}))
            def get(path, params=None):
                payload=urlencode(params).encode() if params is not None else None
                with opener.open(base+path.lstrip("/"),data=payload,timeout=4) as res:
                    self.assertEqual(res.status,200)
                    return res.geturl(),res.read().decode()
            with run_app(cmd,base,opener):
                _,content=get("/")
                self.assertIn("全部虚构",content)
                self.assertIn("蓝纸样例有限公司（虚构）",content)
                csrf=re.search(r'name="_csrf" value="([0-9a-f]+)"',content).group(1)
                _,style=get("/style.css")
                self.assertIn("@media(max-width:720px)",style)
                def post(path, **fields):
                    return get(path,{"_csrf":csrf,**fields})
                detail,html=post("/companies",name="山雀测试企业（虚构）",industry="信息服务",stage="沟通中")
                path=detail.removeprefix(base)
                self.assertIn('山雀测试企业（虚构）',html)
                self.assertIn('王示例（虚构）',post(path+"/contacts",name="王示例（虚构）",email="fictional@example.com")[1])
                self.assertIn('下一步安排内部验收',post(path+"/followups",happened="2026-12-09",channel="会议",
                                                           notes="下一步安排内部验收")[1])
                _,html=post(path+"/tasks",title="确认验收清单",due="2027-01-02")
                self.assertIn("确认验收清单",html)
                task_path=re.search(r'action="(/tasks/\d+/done)"',html).group(1)
                _,html=post(task_path,target="1",**{"from":"all"})
                self.assertIn("已完成",html)
                _,html=get("/?"+urlencode({"q":"王示例"}))
                self.assertIn("山雀测试企业（虚构）",html)
                self.assertNotIn("蓝纸样例有限公司（虚构）",html)
            with run_app(cmd,base,opener):
                _,html=get(path)
                self.assertIn("王示例（虚构）",html)
                self.assertIn("确认验收清单",html)
                self.assertIn("已完成",html)
