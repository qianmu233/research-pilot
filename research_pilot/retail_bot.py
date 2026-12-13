"""Local queue for explicitly authorized Feishu event subscriptions."""
import hashlib
import json
from contextlib import closing
import re
import sqlite3
import time

from .retail import RetailQuery, parse
from .retail_cards import ack_card, result_card, workbench_base

from .retail_graph import create, view
from .workbench_session import connect

REPORT_LOOKUP = re.compile(r'(查看报告|打开任务)\s+([a-f0-9]{10}|[a-f0-9]{32})')
APPROVE_BROWSER = re.compile(r'确认登录\s+([a-f0-9]{12})')


class RetailBot:
    def __init__(self, root, spaces, bindings, tenant, chats=(), bot_id="", *, base_url="http://127.0.0.1:5180", delivery=None, sso=None):
        self.root, self.spaces, self.bindings = root, spaces, bindings
        self.tenant, self.chats, self.bot_id = tenant, frozenset(chats), bot_id
        self.base_url, self.delivery = workbench_base(base_url), delivery
        self.sso = sso
        self.path=root.settings.data_dir/"retail-bot.sqlite3"
        with closing(self.db()) as db,db:
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                message_id TEXT PRIMARY KEY, actor TEXT NOT NULL, account TEXT NOT NULL,
                question TEXT NOT NULL, queued REAL NOT NULL, state TEXT NOT NULL,
                private INTEGER NOT NULL DEFAULT 0)""")
            if "private" not in {column[1] for column in db.execute("PRAGMA table_info(events)")}:
                db.execute("ALTER TABLE events ADD COLUMN private INTEGER NOT NULL DEFAULT 0")

    def db(self):
        return sqlite3.connect(self.path,timeout=.5)

    def workspace(self, account):
        with closing(connect(self.root)) as db:
            row=db.execute("""SELECT id,EXISTS(SELECT 1 FROM legacy_owner WHERE account=id)
                 FROM accounts WHERE id=? AND enabled=1""",(account,)).fetchone()
        if not row:
            return None
        return self.root if row[1] else self.spaces.resolve(account)

    def accept(self, packet):
        """Persist a validated event and return before computing or sending a message."""
        header, event = packet["header"], packet["event"]
        sender, message = event["sender"],event["message"]
        actor=sender["sender_id"]["open_id"]
        account=self.bindings.get(actor)
        if (header.get("tenant_key")!=self.tenant or sender.get("sender_type")!="user"
                or not account or message.get("message_type")!="text"):
            return False
        mentions = message.get("mentions") or []
        private = message.get("chat_type") == "p2p"
        if not private:
            if message.get("chat_id") not in self.chats or not any(
                mention.get("id",{}).get("open_id")==self.bot_id for mention in mentions
            ):
                return False
        ident=message["message_id"]
        if not re.fullmatch(r"om_[0-9a-zA-Z_]{8,96}",ident):
            return False
        question=json.loads(message["content"]).get("text","")
        for mention in mentions:
            question=question.replace(mention.get("key") or "\0"," ")
        question=question.strip()
        if approval := APPROVE_BROWSER.fullmatch(question):
            return bool(private and self.sso and self.sso.approve(self.tenant, actor, approval[1]))
        if not 8<=len(question)<=500 or (not private and REPORT_LOOKUP.fullmatch(question)):
            return False
        # Ignore repeated delivery and enforce a modest per-account queue limit.
        now=time.time()
        with closing(self.db()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            n, = db.execute("SELECT COUNT(*) FROM events WHERE account=? AND (queued>? OR state IN ('queued','running'))",
                            (account,now-60)).fetchone()
            if n>=3:
                return False
            return bool(db.execute("INSERT OR IGNORE INTO events(message_id,actor,account,question,queued,state,private) VALUES(?,?,?,?,?,'queued',?)",
                                   (ident,actor,account,question,now,private)).rowcount)

    def process(self, reply, chart=None):
        with closing(self.db()) as db,db:
            row=db.execute("""SELECT message_id,actor,account,question,private FROM events
                          WHERE state IN ('running','queued') ORDER BY queued LIMIT 1""").fetchone()
            if not row:
                return False
            ident,actor,account,question,private=row
            db.execute("UPDATE events SET state='running' WHERE message_id=?",(ident,))
        state="done"
        try:
            if self.bindings.get(actor)!=account or not (runtime:=self.workspace(account)):
                state="denied"
                return True
            key=hashlib.sha256(("retail-bot:"+self.tenant+":"+ident).encode()).hexdigest()[:32]
            def launch(task):
                return self.sso.issue(self.tenant, actor, account, task) if private and self.sso else None

            lookup = REPORT_LOOKUP.fullmatch(question) if private else None
            if lookup:
                published = self.find_task(runtime, lookup[2], review=lookup[1]=="查看报告")
                if not published:
                    reply(ident,"当前账号未找到唯一的零售任务或报告。请检查编号或在工作台查看。",key)
                else:
                    query = RetailQuery.model_validate(published["research"]["retail_query"])
                    reply(ident,result_card(query,published,self.base_url,private=True,
                                           delivery=self.delivery_state(runtime,published["id"]),
                                           launch_url=launch(published["id"])),key)
                return True
            try:
                query=parse(question)
            except ValueError:
                reply(ident,"请指定历史年月和受支持的经营指标。可查询销售额、商品、地区、复购、退货及经营复盘。",key)
                return True
            if not runtime.store.task(key):
                create(runtime,query,question,key)
                try:
                    reply(ident,ack_card(query,key,self.base_url,private,launch_url=launch(key)),key+"-ack")
                except RuntimeError:
                    # Once the task is durable, a failed acknowledgement must not prevent execution.
                    pass
            if runtime.store.task(key)["status"]!="completed":
                view(runtime).run_task(key)
            if self.bindings.get(actor)!=account or not self.workspace(account):
                state="denied"
                return True
            task=runtime.store.task(key)
            content=result_card(query,task,self.base_url,private=bool(private),launch_url=launch(key))
            if chart and private and query.kind=="diagnosis":
                result=task["research"].get("retail_results",{})
                if image_key:=chart(result):
                    image={"tag":"img","img_key":image_key,
                           "alt":{"tag":"plain_text","content":"商品及地区销售波动贡献"}}
                    content["elements"].insert(3,image)
            reply(ident,content,key)
        except (ValueError,sqlite3.Error,RuntimeError):
            state="failed"
        finally:
            with closing(self.db()) as db,db:
                db.execute("UPDATE events SET state=?,question='' WHERE message_id=?",(state,ident))
        return True


    @staticmethod
    def find_task(runtime, prefix, *, review):
        with runtime.store.lock:
            rows = runtime.store.conn.execute("SELECT id FROM tasks WHERE id LIKE ? LIMIT 2",
                                              (prefix+"%",)).fetchall()
        if len(rows)==1:
            task=runtime.store.task(rows[0][0])
            query = task["research"].get("retail_query")
            if query and (not review or query.get("kind") == "review" and task.get("report")):
                return task
        return None

    def delivery_state(self, runtime, task_id):
        if not self.delivery:
            return None
        try:
            with runtime.store.lock:
                row=runtime.store.conn.execute("""
                    SELECT status,doc_url FROM feishu_deliveries
                    WHERE task_id=? AND config_key=? ORDER BY rowid DESC LIMIT 1
                """,(task_id,self.delivery.identity)).fetchone()
        except sqlite3.OperationalError as error:
            if "no such table: feishu_deliveries" not in str(error):
                raise
            return None
        if row:
            status, url = row
            allowed = re.fullmatch(r"https://"+re.escape(self.delivery.host)+r"/docx/[A-Za-z0-9_]{4,100}", url or "")
            return {"status":status, "url":url if status=="completed" and allowed else None}
        return None
