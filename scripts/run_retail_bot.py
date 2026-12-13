"""Manage the opt-in Feishu listener and enroll a trusted local account."""
import argparse
import asyncio
from contextlib import closing, contextmanager
from io import BytesIO
import json
import logging
import os
from pathlib import Path
from queue import Empty, Queue
import re
import secrets
import sqlite3
import sys
import threading
import time
from uuid import NAMESPACE_URL, uuid5

from scripts.retail_bot_profile import ProfileError, configure, read_profile, save_profile, verify_app
from scripts.run_skills_demo import env_values, load_local_settings


@contextmanager
def inbox_lock(data_dir):
    import msvcrt
    with (data_dir/"retail-bot.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            raise ProfileError("RETAIL_BOT_ALREADY_RUNNING") from None
        yield


def sdk():
    try:
        import lark_oapi as lark
    except ImportError:
        raise ProfileError("INSTALL_RETAIL_BOT_EXTRA") from None
    # The SDK's raw errors can include connection metadata.
    for name in ("lark", "Lark", "lark_oapi"):
        logging.getLogger(name).disabled = True
    return lark


def listen(lark, profile, receive, online):
    asyncio.set_event_loop(asyncio.new_event_loop())

    class Listener(lark.ws.Client):
        async def _connect(self):
            await super()._connect()
            online()

    def event(data):
        try:
            receive(json.loads(lark.JSON.marshal(data)))
        except (ValueError,KeyError,AttributeError,TypeError,sqlite3.Error):
            return

    handler=lark.EventDispatcherHandler.builder("","").register_p2_im_message_receive_v1(event).build()
    try:
        Listener(profile["app_id"],profile["secret"],event_handler=handler,
                 log_level=lark.LogLevel.ERROR).start()
    except Exception:
        raise ProfileError("RETAIL_BOT_CONNECTION_FAILED") from None


def bind(data_dir, profile, *, replace=False):
    if not sys.stdin.isatty():
        raise ProfileError("RETAIL_BOT_BINDING_NEEDS_LOCAL_CONSOLE")
    if not profile:
        raise ProfileError("RETAIL_BOT_CONFIGURE_FIRST")
    if not (account_db:=data_dir/"operator-sessions.sqlite3").is_file():
        raise ProfileError("START_WORKBENCH_AND_CREATE_ACCOUNT_FIRST")
    with closing(sqlite3.connect(account_db.as_uri()+"?mode=ro",uri=True)) as db:
        accounts=db.execute("SELECT id,username,role FROM accounts WHERE enabled=1 ORDER BY role DESC,username").fetchall()
    if not accounts:
        raise ProfileError("CREATE_AN_ENABLED_ACCOUNT_FIRST")
    verify_app(profile['app_id'],profile['secret'])
    lark=sdk()
    bound=Queue(maxsize=1)
    token="绑定 "+secrets.token_hex(5)
    def receive(packet):
        header=packet["header"]
        event=packet["event"]
        sender=event["sender"]
        msg=event["message"]
        if (not token or msg["chat_type"]!="p2p" or msg["message_type"]!="text" or sender["sender_type"]!="user"
                or json.loads(msg["content"])["text"].strip()!=token):
            return
        tenant,actor=header["tenant_key"],sender["sender_id"]["open_id"]
        if re.fullmatch(r"[A-Za-z0-9_-]{3,100}",tenant) and re.fullmatch(r"ou_[A-Za-z0-9]{8,100}",actor):
            if not profile["tenant"] or tenant==profile["tenant"]:
                if profile["bindings"].get(actor) and not replace:
                    if bound.empty():
                        bound.put_nowait(("existing",actor))
                elif bound.empty():
                    bound.put_nowait((tenant,actor))
    def enroll():
        try:
            listen(lark,profile,receive,lambda:None)
        except ProfileError:
            if bound.empty():
                bound.put(("failed",""))
    threading.Thread(target=enroll,daemon=True,name="retail-binding").start()
    print("Send the one-time phrase in a private chat with the configured bot. It expires in 120 seconds.")
    print(token,flush=True)
    try:
        tenant,actor=bound.get(timeout=120)
    except Empty:
        raise ProfileError("RETAIL_BOT_BINDING_EXPIRED") from None
    token=""
    if tenant=="existing":
        print("This Feishu account is already bound; its existing permissions are unchanged.")
        return
    if tenant=="failed":
        raise ProfileError("RETAIL_BOT_CONNECTION_FAILED")
    for index,(_,name,role) in enumerate(accounts,1):
        print(f"{index}. {name} ({role})")
    choice=input("Select a local account number (blank cancels): ").strip()
    if not choice.isascii() or not choice.isdigit() or len(choice)>6 or not 1<=int(choice)<=len(accounts):
        raise ProfileError("RETAIL_BOT_BINDING_CANCELLED")
    ident,name,role=accounts[int(choice)-1]
    if (replace or role=="ADMIN"):
        confirm_binding_admin(account_db)
    with closing(sqlite3.connect(account_db.as_uri()+"?mode=ro",uri=True)) as db:
        current=db.execute("SELECT role FROM accounts WHERE id=? AND enabled=1",(ident,)).fetchone()
    if not current or current[0]!=role:
        raise ProfileError("LOCAL_ACCOUNT_CHANGED")
    if any(bound_actor!=actor and account==ident for bound_actor,account in profile["bindings"].items()):
        raise ProfileError("RETAIL_BOT_ACCOUNT_ALREADY_BOUND")
    profile["tenant"]=tenant
    profile["bindings"][actor]=ident
    approvals=profile.setdefault("admin_bindings",{})
    if role=="ADMIN":
        approvals[actor]=ident
    else:
        approvals.pop(actor,None)
    save_profile(data_dir,profile)
    print("Binding saved. Subsequent launches reuse the mapping and recheck account status.")



def confirm_binding_admin(account_db):
    from getpass import getpass
    from hmac import compare_digest
    from pydantic import SecretStr
    from research_pilot.accounts import derive
    name = input("Authorizing local administrator username: ").strip()
    password = getpass("Authorizing administrator password (hidden): ")
    if not 6 <= len(password) <= 128:
        raise ProfileError("RETAIL_BOT_ADMIN_AUTH_FAILED")
    with closing(sqlite3.connect(account_db.as_uri()+"?mode=ro",uri=True)) as db:
        row = db.execute("""SELECT salt,verifier,COALESCE((SELECT seed FROM demo_credentials WHERE account=id),0)
                            FROM accounts WHERE username=? AND role='ADMIN' AND enabled=1""", (name,)).fetchone()
    if not row or not compare_digest(derive(SecretStr(password), row[0], row[2]), row[1]):
        raise ProfileError("RETAIL_BOT_ADMIN_AUTH_FAILED")

def run(data_dir, profile, url, demo, *, env_only=False):
    if profile is None and env_only:
        profile={"app_id":os.getenv("RESEARCH_RETAIL_BOT_APP_ID"),"secret":os.getenv("RESEARCH_RETAIL_BOT_APP_SECRET"),
                 "tenant":os.getenv("RESEARCH_RETAIL_BOT_TENANT"),
                 "bindings":json.loads(os.getenv("RESEARCH_RETAIL_BOT_BINDINGS","{}"))}
    if not profile or not all(profile.get(key) for key in ("app_id","secret","tenant","bindings")):
        raise ProfileError("CONFIGURE_AND_BIND_FEISHU_FIRST")
    account_db=data_dir/"operator-sessions.sqlite3"
    with closing(sqlite3.connect(account_db.as_uri()+"?mode=ro",uri=True)) as db:
        active_accounts={row[0] for row in db.execute("SELECT id FROM accounts WHERE enabled=1")}
    if not active_accounts.intersection(profile["bindings"].values()):
        raise ProfileError("NO_ENABLED_BOUND_ACCOUNT")
    verify_app(profile["app_id"],profile["secret"])
    lark=sdk()
    from lark_oapi.api.im.v1 import CreateImageRequest, CreateImageRequestBody, ReplyMessageRequest, ReplyMessageRequestBody
    from research_pilot.accounts import Workspaces
    from research_pilot.config import Settings
    from research_pilot.feishu import FeishuConfig
    from research_pilot.feishu_sso import Issuer, load_saved_profile
    from research_pilot.retail_bot import RetailBot
    from research_pilot.retail_cards import card, contribution_png
    from research_pilot.runtime import ResearchRuntime

    delivery = FeishuConfig.from_env() if os.getenv("RESEARCH_FEISHU_MODE")=="live" else None
    env=os.environ
    env["RESEARCH_DATA_DIR"]=str(data_dir)
    env.update(RESEARCH_MODEL_BACKEND="mock",RESEARCH_RETRIEVAL_BACKEND="lexical",
               RESEARCH_WORKBENCH_MODE="1",RESEARCH_SKILLS_ENABLED="1",RESEARCH_CORPUS_ENABLED="1",
               RESEARCH_EVIDENCE_QUALITY="0",RESEARCH_MEMORY_ENABLED="0",RESEARCH_SANDBOX_ENABLED="0",
               RESEARCH_ANALYTICS_ENABLED="0",RESEARCH_PLATFORM_ENABLED="0",RESEARCH_FEISHU_MODE="off")
    env.pop("RESEARCH_ERP_MCP_URL",None)
    root=ResearchRuntime(Settings.from_env())
    if not root.retail:
        raise ProfileError("RETAIL_SNAPSHOT_UNAVAILABLE")
    issuer = Issuer(root, url, lambda: load_saved_profile(root))
    issuer.setup()
    bot_id=env.get("RESEARCH_RETAIL_BOT_OPEN_ID","")
    bot=RetailBot(root,Workspaces(root,demo=demo),profile["bindings"],profile["tenant"],
                  env.get("RESEARCH_RETAIL_BOT_GROUPS","").split(",") if bot_id else (),bot_id,
                  base_url=url,delivery=delivery,sso=issuer)
    client=lark.Client.builder().app_id(profile["app_id"]).app_secret(profile["secret"]).log_level(lark.LogLevel.ERROR).build()

    def reply(message,content,key):
        content=content if isinstance(content,dict) else card("经营分析助手",content)
        def send(payload):
            body=ReplyMessageRequestBody.builder().msg_type("interactive").content(
                json.dumps(payload,ensure_ascii=False)).uuid(str(uuid5(NAMESPACE_URL,"retail-bot:"+key))).build()
            request=ReplyMessageRequest.builder().message_id(message).request_body(body).build()
            return client.im.v1.message.reply(request)

        try:
            response=send(content)
            if response.success():
                return
            reduced=[node for node in content["elements"] if node["tag"] not in {"action","img"}]
            if response.code==230099 and len(reduced)<len(content["elements"]):
                # The service explicitly rejected the card. A timeout remains unresolved.
                if send({**content,"elements":reduced}).success():
                    print("Feishu delivered using the compatibility card.",flush=True)
                    return
        except Exception:
            pass
        print("Feishu reply failed. Check message permissions and client availability.",flush=True)
        raise RuntimeError("RETAIL_BOT_REPLY_FAILED")

    font=Path(env.get("WINDIR","C:/Windows"))/"Fonts"/"msyh.ttc"
    def image(result):
        try:
            png=contribution_png(result,font)
            if png:
                req=CreateImageRequest.builder().request_body(CreateImageRequestBody.builder()
                      .image_type("message").image(BytesIO(png)).build()).build()
                response=client.im.v1.image.create(req)
                if response.success():
                    return response.data.image_key
        except Exception:
            # SDK and local font/PNG errors must not suppress a valid text result.
            pass
        print("Feishu diagnostic image unavailable; sending the contribution table.",flush=True)
        return None

    def work():
        while True:
            try:
                busy=bot.process(reply,image if env.get("RESEARCH_RETAIL_BOT_IMAGES")=="1" else None)
            except sqlite3.Error:
                busy=False
            if not busy:
                time.sleep(.5)

    started=False
    def online():
        nonlocal started
        if not started:
            print("Feishu SDK connected; local identity bindings loaded.",flush=True)
            threading.Thread(target=work,daemon=True,name="retail-inbox").start()
            started=True
    listen(lark,profile,bot.accept,online)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("run","configure","bind","rebind"),default="run",nargs="?")
    parser.add_argument("--environment",action="store_true",help="Allow legacy credentials injected into this process.")
    args=parser.parse_args()
    from research_pilot.accounts import loopback_demo
    config=Path(os.getenv("RESEARCH_SKILLS_CONFIG",".env.local-first"))
    load_local_settings(config)
    data_dir=Path(os.getenv("RESEARCH_DATA_DIR","data/enterprise-platform")).resolve()
    data_dir.mkdir(parents=True,exist_ok=True)
    try:
        with inbox_lock(data_dir):
            if args.action=="configure":
                configure(data_dir)
            elif args.action in {"bind","rebind"}:
                bind(data_dir,read_profile(data_dir),replace=args.action=="rebind")
            else:
                url=os.getenv("RESEARCH_WORKBENCH_URL") or "http://127.0.0.1:"+os.getenv("DEMO_FRONTEND_PORT","5180")
                demo=loopback_demo("127.0.0.1",os.environ,env_values(config) if config.is_file() else {})
                run(data_dir,read_profile(data_dir),url,demo,env_only=args.environment)
    except (KeyboardInterrupt,EOFError):
        raise SystemExit("Feishu listener stopped.") from None
    except ProfileError as error:
        raise SystemExit(str(error)) from None
    except (ValueError,OSError,sqlite3.Error):
        raise SystemExit("RETAIL_BOT_LOCAL_CONFIG_OR_DATABASE_ERROR") from None


if __name__=="__main__":
    main()
