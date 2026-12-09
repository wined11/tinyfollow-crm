"""TinyFollow CRM: a dependency-free, loopback-only CRM starter."""
import argparse
from contextlib import closing
from datetime import date, timedelta
from html import escape
from hmac import compare_digest
from pathlib import Path
import re
import secrets
import sqlite3
from urllib.parse import parse_qs
from wsgiref.simple_server import make_server

STAGES = ("潜在客户", "沟通中", "合作中", "已归档")
SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 120),
 industry TEXT NOT NULL DEFAULT '', stage TEXT NOT NULL
 CHECK(stage IN ('潜在客户','沟通中','合作中','已归档')), notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS contacts (
 id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id),
 name TEXT NOT NULL, position TEXT NOT NULL, email TEXT NOT NULL, phone TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS followups (
 id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id),
 happened TEXT NOT NULL, channel TEXT NOT NULL, notes TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
 id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL REFERENCES companies(id),
 title TEXT NOT NULL, due TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0 CHECK(done IN (0,1))
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS contacts_company ON contacts(company_id);
CREATE INDEX IF NOT EXISTS followups_company ON followups(company_id,happened);
CREATE INDEX IF NOT EXISTS tasks_company ON tasks(company_id);
CREATE INDEX IF NOT EXISTS tasks_queue ON tasks(done,due);
"""
HOST = re.compile(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?", re.IGNORECASE)
COMPANY = re.compile(r"/companies/([1-9][0-9]{0,13})(?:/(edit|contacts|followups|tasks))?")
TOGGLE = re.compile(r"/tasks/([1-9][0-9]{0,13})/done")
STYLE = (Path(__file__).resolve().parent / "style.css").read_text(encoding="utf-8")
SECURITY = [
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("Content-Security-Policy", "default-src 'none'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"),
]

def h(value):
    return escape(str(value), quote=True)

def connect(path):
    cx = sqlite3.connect(path, timeout=5)
    cx.row_factory = sqlite3.Row
    cx.execute("PRAGMA foreign_keys=ON")
    return cx

def seed(cx):
    if cx.execute("SELECT 1 FROM settings WHERE key='demo_seeded'").fetchone():
        return
    if cx.execute("SELECT 1 FROM companies LIMIT 1").fetchone():
        raise ValueError("数据库已有企业，演示数据只能装入空数据库。")
    a = cx.execute("INSERT INTO companies(name,industry,stage,notes) VALUES (?,?,?,?)",
                   ("蓝纸样例有限公司（虚构）", "软件服务", "沟通中", "演示：资料确认后安排下次交流。")).lastrowid
    b = cx.execute("INSERT INTO companies(name,industry,stage,notes) VALUES (?,?,?,?)",
                   ("小松果样例工作室（虚构）", "设计服务", "潜在客户", "演示：首次接触。")).lastrowid
    today = date.today()
    cx.execute("INSERT INTO contacts(company_id,name,position,email,phone) VALUES (?,?,?,?,?)",
               (a,"何示例（虚构）","项目接口","demo-contact@example.com",""))
    cx.execute("INSERT INTO followups(company_id,happened,channel,notes) VALUES (?,?,?,?)",
               (a,today.isoformat(),"线上会议","演示：确认下次会议需要准备一页说明。"))
    cx.executemany("INSERT INTO tasks(company_id,title,due) VALUES (?,?,?)",
                  [(a,"整理下次会议说明",today.isoformat()),(b,"核对业务范围",(today+timedelta(days=2)).isoformat())])
    cx.execute("INSERT INTO settings VALUES ('demo_seeded','1')")

def input_field(name, label, value="", *, required=False, kind="text", limit=120):
    req = " required" if required else ""
    maxlen = f' maxlength="{limit}"' if kind not in ("date",) else ""
    return f'<label>{h(label)}<input name="{name}" type="{kind}" value="{h(value)}"{maxlen}{req}></label>'

def area(name, label, value="", required=False):
    return f'<label>{h(label)}<textarea name="{name}" rows="3" maxlength="4000"' + (
        " required" if required else "") + f'>{h(value)}</textarea></label>'

def stage_field(current):
    return '<label>客户阶段<select name="stage">' + "".join(
        '<option' + (' selected' if s == current else '') + f'>{h(s)}</option>' for s in STAGES
    ) + '</select></label>'

def title(name, desc):
    return f'<div class="eyebrow">TINYFOLLOW / CRM</div><h1>{h(name)}</h1><p class="intro">{h(desc)}</p>'

def panel(name, body):
    return f'<section class="panel"><h2>{h(name)}</h2>{body}</section>'

def empty(message):
    return f'<p class="empty">{h(message)}</p>'

def form(action, token, fields, label):
    return (f'<form action="{action}" method="post"><input type="hidden" name="_csrf" value="{h(token)}">'
            f'{fields}<button type="submit">{h(label)}</button></form>')

def card_list(items):
    return '<ul class="items">' + "".join(f'<li>{i}</li>' for i in items) + '</ul>'

def page(name, body, demo):
    mode = "演示数据 · 全部虚构" if demo else "本机工作区 · 单用户"
    return (f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{h(name)} · 轻跟进 CRM</title><link rel="stylesheet" href="/style.css"></head>'
            f'<body><header><a class="brand" href="/">轻跟进 <span>CRM</span></a>'
            '<nav aria-label="主导航"><a href="/">企业档案</a><a href="/tasks">待办</a></nav>'
            f'<span class="mode">{mode}</span></header><main>{body}</main>'
            '<footer>轻跟进 CRM · 数据保存在当前电脑，不会发送到第三方</footer></body></html>')

def company_fields(item):
    return (input_field("name","企业名称",item.get("name",""),required=True)
            + input_field("industry","行业",item.get("industry",""))
            + stage_field(item.get("stage",STAGES[0])) + area("notes","企业情况",item.get("notes","")))

def render_home(cx, token, query, stage):
    counts = [cx.execute(s).fetchone()[0] for s in (
        "SELECT count(*) FROM companies","SELECT count(*) FROM contacts",
        "SELECT count(*) FROM tasks WHERE done=0")]
    data = cx.execute("""
      SELECT c.* FROM companies c
      WHERE (? = '' OR c.stage = ?)
        AND (? = '' OR instr(lower(c.name),lower(?)) > 0 OR instr(lower(c.industry),lower(?)) > 0
          OR EXISTS (SELECT 1 FROM contacts p WHERE p.company_id=c.id AND instr(lower(p.name),lower(?))>0))
      ORDER BY id DESC LIMIT 200
    """, (stage,stage,query,query,query,query)).fetchall()
    stats = '<div class="stats">' + ''.join(
        f'<div><span>{label}</span><strong>{n}</strong></div>'
        for label,n in zip(("企业档案","联系人","未完成待办"),counts)) + '</div>'
    stages = '<option value="">全部阶段</option>' + ''.join(
        '<option' + (' selected' if s==stage else '') + f'>{h(s)}</option>' for s in STAGES)
    filters = (f'<form class="filters" method="get" action="/">{input_field("q","搜索企业、联系人或行业",query)}'
               f'<label>阶段<select name="stage">{stages}</select></label><button>筛选</button></form>')
    entries = card_list([
        f'<a class="entry" href="/companies/{c["id"]}">{h(c["name"])}</a>'
        f'<span class="chip">{h(c["stage"])}</span><small>{h(c["industry"] or "未填写行业")}</small>'
        for c in data
    ]) if data else empty("没有匹配的企业。可调整筛选条件，或先新增企业。")
    more = '<p class="hint">最多显示 200 条，请使用搜索缩小范围。</p>' if len(data)==200 else ''
    return (title("企业档案","把每家企业的联系人、沟通和下一步放在一起。") + stats
            + '<div class="layout">' + panel("企业列表",filters + entries + more)
            + panel("新增企业",form("/companies",token,company_fields({}),"创建企业")) + '</div>')

def task_row(t, token, *, link):
    late = not t["done"] and t["due"] < date.today().isoformat()
    status = "已完成" if t["done"] else ("已逾期" if late else "待完成")
    css = " overdue" if late else ""
    comp = (f'<a href="/companies/{t["company_id"]}">{h(t["company_name"])}</a> · ' if link else '')
    hidden = '<input type="hidden" name="from" value="all">' if link else ''
    hidden += f'<input type="hidden" name="target" value="{1-int(t["done"])}">'
    action = form(f'/tasks/{t["id"]}/done',token,hidden,"重新打开" if t["done"] else "标记完成")
    return (f'<div class="task"><div><b>{h(t["title"])}</b><span class="chip{css}">{status}</span>'
            f'<small>{comp}截止 {h(t["due"])}</small></div>{action}</div>')

def render_tasks(cx, token):
    rows = cx.execute("""
      SELECT t.*, c.name AS company_name FROM tasks t JOIN companies c ON c.id=t.company_id
      ORDER BY t.done,t.due,t.id LIMIT 300
    """).fetchall()
    return title("待办清单","先处理已逾期和最早到期的事项。") + panel(
        "跨企业待办",card_list([task_row(t,token,link=True) for t in rows])
        if rows else empty("还没有待办，可在企业详情中创建。"))

def render_company(cx, company, token):
    n = company["id"]; base = f"/companies/{n}"
    contacts = cx.execute("SELECT * FROM contacts WHERE company_id=? ORDER BY id DESC LIMIT 100",(n,)).fetchall()
    logs = cx.execute("SELECT * FROM followups WHERE company_id=? ORDER BY happened DESC,id DESC LIMIT 150",(n,)).fetchall()
    tasks = cx.execute("SELECT * FROM tasks WHERE company_id=? ORDER BY done,due,id LIMIT 150",(n,)).fetchall()
    contact_list = card_list([
        f'<b>{h(c["name"])}</b> <span>{h(c["position"])}</span>'
        f'<small>{h(" · ".join(v for v in (c["email"],c["phone"]) if v))}</small>' for c in contacts
    ]) if contacts else empty("尚未登记联系人。")
    log_list = card_list([
        f'<small>{h(l["happened"])} · {h(l["channel"])}</small><div class="notes">{h(l["notes"])}</div>'
        for l in logs
    ]) if logs else empty("还没有跟进记录。")
    task_list = card_list([task_row(t,token,link=False) for t in tasks]) if tasks else empty("还没有待办。")
    c_fields = (input_field("name","联系人姓名",required=True) + input_field("position","职务")
                + input_field("email","邮件地址",kind="email",limit=250) + input_field("phone","电话",kind="tel",limit=40))
    f_fields = (input_field("happened","跟进日期",date.today().isoformat(),required=True,kind="date")
                + input_field("channel","跟进方式",required=True,limit=60) + area("notes","沟通内容和结论",required=True))
    t_fields = input_field("title","待办事项",required=True) + input_field("due","截止日期",required=True,kind="date")
    return (f'<a href="/">← 返回企业列表</a>{title(company["name"],company["stage"] + " · " + (company["industry"] or "未填写行业"))}'
            '<div class="layout">'
            + '<div class="column">'
            + panel("跟进记录",log_list+form(base+"/followups",token,f_fields,"新增跟进"))
            + panel("待办事项",task_list+form(base+"/tasks",token,t_fields,"创建待办"))
            + '</div><div class="column">'
            + panel("企业信息",form(base+"/edit",token,company_fields(dict(company)),"保存企业信息"))
            + panel("联系人",contact_list+form(base+"/contacts",token,c_fields,"新增联系人"))+'</div></div>')

def form_text(data, key, label, required=False, limit=120):
    s = data.get(key,"").strip()
    if required and not s:
        raise ValueError(f"请填写{label}。")
    if len(s) > limit or "\x00" in s:
        raise ValueError(f"{label}太长或含无法保存的字符。")
    return s

def form_date(data, key, label):
    s = form_text(data,key,label,True,10)
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}",s):
            raise ValueError
        return date.fromisoformat(s).isoformat()
    except ValueError as exc:
        raise ValueError(f"{label}无效，请使用实际日期。") from exc

def company_values(data):
    s = form_text(data,"stage","客户阶段",True)
    if s not in STAGES:
        raise ValueError("客户阶段无效。")
    return (form_text(data,"name","企业名称",True),form_text(data,"industry","行业"),s,
            form_text(data,"notes","企业情况",limit=4000))

class App:
    def __init__(self, db, demo=False):
        self.db = Path(db)
        self.db.parent.mkdir(parents=True,exist_ok=True)
        self.token = secrets.token_hex(32)
        with closing(connect(self.db)) as cx, cx:
            cx.executescript(SCHEMA)
            if demo:
                seed(cx)
            self.demo = bool(cx.execute("SELECT 1 FROM settings WHERE key='demo_seeded'").fetchone())

    def respond(self, start, status, doc, media="text/html; charset=utf-8", extra=()):
        raw = doc.encode("utf-8")
        start(status,[("Content-Type",media),("Content-Length",str(len(raw))),*SECURITY,*extra])
        return [raw]

    def error(self, start, status, message, back="/"):
        return self.respond(start,status,page("提示",title("请检查后重试",message)
                           +f'<a href="{h(back)}">返回</a>',self.demo))

    def redirect(self,start,path):
        return self.respond(start,"303 See Other","",extra=(("Location",path),))

    def __call__(self, env, start):
        if not HOST.fullmatch(env.get("HTTP_HOST","")):
            return self.error(start,"400 Bad Request","只支持本机地址。")
        method = env.get("REQUEST_METHOD")
        path = env.get("PATH_INFO","")
        if method not in ("GET","POST"):
            return self.respond(start,"405 Method Not Allowed","",extra=(("Allow","GET, POST"),))
        match = COMPANY.fullmatch(path)
        toggle = TOGGLE.fullmatch(path)
        with closing(connect(self.db)) as cx, cx:
            if method == "GET":
                if path == "/":
                    q = parse_qs(env.get("QUERY_STRING","")[:2048])
                    query = q.get("q",[""])[0][:120]
                    stage = q.get("stage",[""])[0]
                    return self.respond(start,"200 OK",page("企业档案",render_home(cx,self.token,query,stage if stage in STAGES else ""),self.demo))
                if path == "/tasks":
                    return self.respond(start,"200 OK",page("待办清单",render_tasks(cx,self.token),self.demo))
                if path == "/style.css":
                    return self.respond(start,"200 OK",STYLE,media="text/css; charset=utf-8")
                if match and not match.group(2):
                    record = cx.execute("SELECT * FROM companies WHERE id=?",(int(match.group(1)),)).fetchone()
                    if record:
                        return self.respond(start,"200 OK",page(record["name"],render_company(cx,record,self.token),self.demo))
                return self.error(start,"404 Not Found","未找到这个页面。")
            if not (path == "/companies" or match and match.group(2) or toggle):
                return self.error(start,"404 Not Found","未找到这个操作。")
            if env.get("CONTENT_TYPE","").split(";")[0].strip().lower() != "application/x-www-form-urlencoded":
                return self.error(start,"415 Unsupported Media Type","请从本机页面提交表单。")
            try:
                length = int(env.get("CONTENT_LENGTH",""))
                if not 0 < length <= 65_536:
                    raise ValueError
                data = {k:v[0] for k,v in parse_qs(env["wsgi.input"].read(length).decode("utf-8"),
                                                   keep_blank_values=True,max_num_fields=20).items()}
            except (ValueError, UnicodeError):
                return self.error(start,"400 Bad Request","表单过长或格式无效。")
            if not compare_digest(data.get("_csrf","").encode("utf-8"),self.token.encode("ascii")):
                return self.error(start,"403 Forbidden","表单已失效，请刷新页面后再提交。")
            back = f'/companies/{match.group(1)}' if match else '/'
            try:
                if path == "/companies":
                    c = cx.execute("INSERT INTO companies(name,industry,stage,notes) VALUES (?,?,?,?)",company_values(data))
                    return self.redirect(start,f"/companies/{c.lastrowid}")
                if toggle:
                    tid = int(toggle.group(1))
                    row = cx.execute("SELECT company_id FROM tasks WHERE id=?",(tid,)).fetchone()
                    if not row:
                        return self.error(start,"404 Not Found","待办不存在。")
                    target = data.get("target","")
                    if target not in ("0","1"):
                        raise ValueError("请输入有效的待办状态。")
                    cx.execute("UPDATE tasks SET done=? WHERE id=?",(int(target),tid))
                    return self.redirect(start,"/tasks" if data.get("from")=="all" else f'/companies/{row["company_id"]}')
                cid = int(match.group(1))
                if not cx.execute("SELECT 1 FROM companies WHERE id=?",(cid,)).fetchone():
                    return self.error(start,"404 Not Found","企业档案不存在。")
                action = match.group(2)
                if action == "edit":
                    cx.execute("UPDATE companies SET name=?,industry=?,stage=?,notes=? WHERE id=?",
                               (*company_values(data),cid))
                elif action == "contacts":
                    mail = form_text(data,"email","邮件地址",limit=250)
                    if mail and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+",mail):
                        raise ValueError("邮件地址格式无效。")
                    cx.execute("INSERT INTO contacts(company_id,name,position,email,phone) VALUES (?,?,?,?,?)",
                               (cid,form_text(data,"name","联系人姓名",True),form_text(data,"position","职务"),
                                mail,form_text(data,"phone","电话",limit=40)))
                elif action == "followups":
                    cx.execute("INSERT INTO followups(company_id,happened,channel,notes) VALUES (?,?,?,?)",
                               (cid,form_date(data,"happened","跟进日期"),form_text(data,"channel","跟进方式",True,60),
                                form_text(data,"notes","沟通内容",True,4000)))
                else:
                    cx.execute("INSERT INTO tasks(company_id,title,due) VALUES (?,?,?)",
                               (cid,form_text(data,"title","待办事项",True),form_date(data,"due","截止日期")))
                return self.redirect(start,back)
            except ValueError as exc:
                return self.error(start,"400 Bad Request",str(exc),back)

def main():
    parser = argparse.ArgumentParser(description="轻跟进 CRM · 单用户本机版")
    parser.add_argument("--demo",action="store_true",help="载入虚构示例，同时默认使用独立演示数据库")
    parser.add_argument("--db",type=Path,help="指定本地 SQLite 文件")
    parser.add_argument("--port",type=int,default=8768)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口必须为 1–65535。")
    db = args.db or Path("data") / ("demo.sqlite3" if args.demo else "crm.sqlite3")
    try:
        app = App(db,args.demo)
    except (OSError,sqlite3.Error,ValueError) as exc:
        parser.error(str(exc))
    with make_server("127.0.0.1",args.port,app) as server:
        print(f"浏览器打开 http://127.0.0.1:{args.port} | {db} | Ctrl+C 退出",flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

if __name__ == "__main__":
    main()
