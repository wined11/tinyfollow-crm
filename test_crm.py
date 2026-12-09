import io
from pathlib import Path
import re
import tempfile
import unittest
from datetime import date, timedelta
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults
from wsgiref.validate import validator

from app import App, connect

class CRMTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.file = Path(self.temp.name)/"fixture.sqlite3"
        self.app = App(self.file)

    def request(self, path, method="GET", data=None, host="127.0.0.1:8768", kind=None):
        env = {}
        setup_testing_defaults(env)
        p, _, q = path.partition("?")
        body = urlencode(data or {}).encode()
        env.update(PATH_INFO=p,QUERY_STRING=q,REQUEST_METHOD=method,HTTP_HOST=host,
                   CONTENT_LENGTH=str(len(body)),CONTENT_TYPE=kind or "application/x-www-form-urlencoded")
        env["wsgi.input"]=io.BytesIO(body)
        env.pop("SCRIPT_NAME",None)
        env["SCRIPT_NAME"]=""
        state={}
        def start(status, headers, exc_info=None):
            state.update(status=int(status.split()[0]),headers=dict(headers))
        result=validator(self.app)(env,start)
        try:
            state["text"]=b''.join(result).decode()
        finally:
            result.close()
        return state

    def post(self,path,**fields):
        return self.request(path,"POST",{"_csrf": self.app.token,**fields})

    def company(self,name="蓝纸测试公司（虚构）",stage="沟通中"):
        result=self.post("/companies",name=name,stage=stage,industry="软件服务")
        self.assertEqual(result["status"],303)
        return result["headers"]["Location"]

    def test_dashboard_is_empty_without_demo(self):
        r=self.request("/")
        self.assertEqual(r["status"],200)
        self.assertIn("没有匹配的企业",r["text"])
        self.assertIn("no-store",r["headers"]["Cache-Control"])

    def test_demo_is_repeatable_and_distinct_from_empty_database(self):
        self.app=App(self.file,demo=True)
        self.assertIn("全部虚构",self.request("/")["text"])
        self.app=App(self.file,demo=True)
        with connect(self.file) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM companies").fetchone()[0],2)
            self.assertEqual(cx.execute("SELECT count(*) FROM tasks").fetchone()[0],2)
        self.app=App(Path(self.temp.name)/"empty.sqlite3")
        self.assertNotIn("蓝纸样例有限公司",self.request("/")["text"])

    def test_demo_refuses_to_mix_with_existing_data(self):
        self.company()
        with self.assertRaises(ValueError):
            App(self.file,demo=True)

    def test_contact_followup_task_and_restart(self):
        base=self.company()
        self.assertEqual(self.post(base+"/contacts",name="郑样例",email="hello@example.com")["status"],303)
        self.assertEqual(self.post(base+"/followups",happened="2026-11-30",channel="会议",notes="确认资料范围")["status"],303)
        yesterday=(date.today()-timedelta(days=1)).isoformat()
        self.assertEqual(self.post(base+"/tasks",title="核对材料",due=yesterday)["status"],303)
        self.app=App(self.file)
        detail=self.request(base)["text"]
        for content in ["郑样例","hello@example.com","确认资料范围","核对材料","已逾期"]:
            self.assertIn(content,detail)
        tasks=self.request("/tasks")["text"]
        endpoint=re.search(r'action="(/tasks/\d+/done)"',tasks).group(1)
        self.assertEqual(self.post(endpoint,target="1",**{"from":"all"})["headers"]["Location"],"/tasks")
        self.assertEqual(self.post(endpoint,target="1")["status"],303)
        self.assertIn("已完成",self.request("/tasks")["text"])
        self.assertEqual(self.post(endpoint,target="0")["status"],303)
        self.assertIn("已逾期",self.request("/tasks")["text"])

    def test_edit_and_search_by_contact(self):
        base=self.company()
        self.company("另一个虚构企业", "潜在客户")
        self.post(base+"/contacts",name="张测试")
        self.post(base+"/edit",name="蓝纸改名",stage="合作中",industry="工业设计")
        q=urlencode({"q":"张测试","stage":"合作中"})
        result=self.request("/?"+q)["text"]
        self.assertIn("蓝纸改名",result)
        self.assertNotIn("另一个虚构企业",result)
        self.assertIn("工业设计",result)

    def test_missing_company_does_not_create_orphans(self):
        self.assertEqual(self.post("/companies/987/tasks",title="无所属",due="2026-12-09")["status"],404)
        self.assertEqual(self.request("/companies/987")["status"],404)
        with connect(self.file) as cx:
            self.assertEqual(cx.execute("SELECT count(*) FROM tasks").fetchone()[0],0)

    def test_invalid_inputs(self):
        base=self.company()
        self.assertEqual(self.post("/companies",name="",stage="潜在客户")["status"],400)
        self.assertEqual(self.post(base+"/contacts",name="测试",email="not-an-email")["status"],400)
        self.assertEqual(self.post(base+"/followups",happened="2026-02-30",channel="会议",notes="测试")["status"],400)
        self.assertEqual(self.post(base+"/tasks",title="测试",due="20261209")["status"],400)

    def test_post_guards_host_csrf_and_mime(self):
        self.assertEqual(self.request("/",host="external.test")["status"],400)
        self.assertEqual(self.request("/companies","POST",{"_csrf":"不正确","name":"测试"})["status"],403)
        self.assertEqual(self.request("/companies","POST",kind="application/json")["status"],415)
        self.assertEqual(self.request("/","PUT")["status"],405)

    def test_user_text_is_escaped(self):
        base=self.company('<script>alert("not executed")</script>')
        out=self.request(base)["text"]
        self.assertIn("&lt;script&gt;",out)
        self.assertNotIn("<script>",out)

if __name__=="__main__":
    unittest.main()
