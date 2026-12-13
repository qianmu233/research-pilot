import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from research_pilot.retail import RetailQuery, parse
from research_pilot.retail_bot import RetailBot
from research_pilot.retail_cards import ack_card, contribution_png, result_card, workbench_base
from scripts.retail_bot_profile import ProfileError, read_profile, save_profile
from test_retail_final_acceptance import packet
from test_retail_vertical import snapshot
from research_pilot.config import Settings
from research_pilot.feishu import FeishuConfig
from research_pilot.runtime import ResearchRuntime


@pytest.mark.skipif(os.name != "nt", reason="Test exercises actual Windows CurrentUser DPAPI.")
def test_profile_is_protected_and_reusable(tmp_path):
    profile = {"version":1,"app_id":"cli_fixture123456", "secret":"fixture-protected-only",
               "tenant":"fixture-tenant","bindings":{"ou_fixture123":"local-account"}}
    assert read_profile(tmp_path) is None
    save_profile(tmp_path, profile)
    raw = (tmp_path/"retail-bot.dpapi").read_bytes()
    assert profile["secret"].encode() not in raw and b"ou_fixture123" not in raw
    assert read_profile(tmp_path)==profile
    (tmp_path/"retail-bot.dpapi").write_bytes(b"corrupt profile")
    with pytest.raises(ProfileError, match="RETAIL_BOT_PROFILE_UNREADABLE"):
        read_profile(tmp_path)


def test_real_result_rendering_and_safe_links(snapshot):
    query = parse("分析2011年11月相比10月的销售变化，找出主要商品和国家贡献")
    data = {key:snapshot.result(query,key) for key in ("sales","diagnosis")}
    ident="a"*32
    base=workbench_base("http://127.0.0.1:5191/")
    with pytest.raises(ValueError):
        workbench_base("http://example.org")
    task = {"id":ident, "report":"report", "research":{"retail_results":data,"quality":"full"}}
    payload = result_card(query,task,base,private=True)
    encoded = json.dumps(payload,ensure_ascii=False)
    assert "£16.00" in encoded and "£13.00" in encoded and "£6.3333" in encoded and "433.33%" in encoded
    assert "商品贡献" in encoded and "地区贡献" in encoded
    assert data["diagnosis"]["sku"]["positive"][0]["label"] in encoded
    assert f"{base}/?task={ident}" in encoded
    assert ident not in json.dumps(ack_card(query,ident,base,False),ensure_ascii=False)
    assert "action" not in json.dumps(result_card(query,task,base))
    if os.name=="nt":
        font=Path(os.environ["WINDIR"])/"Fonts"/"msyh.ttc"
        if font.is_file():
            assert contribution_png(data,font).startswith(b"\x89PNG\r\n\x1a\n")


def test_queue_report_links_and_replayed_messages(snapshot,tmp_path,monkeypatch):
    rt=ResearchRuntime(Settings(data_dir=tmp_path/"workspace"))
    config=FeishuConfig("live",host="example.feishu.cn")
    try:
        bindings={"ou_member":"local-account"}
        bot=RetailBot(rt,None,bindings,"tenant-fixture",delivery=config)
        monkeypatch.setattr(bot,"workspace",lambda account:rt if account=="local-account" else None)
        request=packet("om_reviewcase123","生成2011年11月经营复盘报告")
        replies=[]
        assert bot.accept(request) and bot.process(lambda *args:replies.append(args))
        assert len(replies)==2 and "已受理" in json.dumps(replies[0][1],ensure_ascii=False)
        assert "尚未审批交付" in json.dumps(replies[1][1],ensure_ascii=False)
        ident=rt.store.list_tasks(10)[0]["id"]
        assert not RetailBot(rt,None,bindings,"tenant-fixture").accept(request)
        with rt.store.lock, rt.store.conn:
            rt.store.conn.execute("CREATE TABLE IF NOT EXISTS feishu_deliveries (task_id,config_key,status,doc_url)")
            rt.store.conn.execute("INSERT INTO feishu_deliveries(task_id,config_key,status,doc_url) VALUES(?,?,?,?)",
                                  (ident,config.identity,"completed","https://example.feishu.cn/docx/fixture"))
        check=packet("om_lookupcase123","查看报告 "+ident[:10])
        assert not bot.accept(packet("om_outsidecase123","查看报告 "+ident[:10],actor="ou_other"))
        assert bot.accept(check) and bot.process(lambda *args:replies.append(args))
        assert len(rt.store.list_tasks(10))==1
        assert "https://example.feishu.cn/docx/fixture" in json.dumps(replies[-1][1])
        with rt.store.lock, rt.store.conn:
            rt.store.conn.execute("UPDATE feishu_deliveries SET doc_url='https://example.org/docx/fixture'")
        assert bot.delivery_state(rt,ident)["url"] is None
    finally:
        rt.close()


def test_legacy_inbox_gets_private_flag_without_losing_deduplication(tmp_path):
    with sqlite3.connect(tmp_path/"retail-bot.sqlite3") as db:
        db.execute("CREATE TABLE events (message_id PRIMARY KEY,actor,account,question,queued,state)")
        db.execute("INSERT INTO events VALUES('om_existing123','ou_member','local-account','',0,'done')")
    bot=RetailBot(SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path)),None,
                  {"ou_member":"local-account"},"tenant-fixture")
    assert not bot.accept(packet("om_existing123","查询2011年11月的净销售额"))
