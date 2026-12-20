# -*- coding: utf-8 -*-
"""成熟化: 概念同义扩展 / 硅基流动重试缓存状态 / doctor 嵌入行。"""
import os

from learning_harness.memory import embedding as emb
from learning_harness.memory.retriever import concept_tokens


def test_paraphrase_concepts_align():
    assert "money" in concept_tokens("账上欠的款子怎么标")
    assert "money" in concept_tokens("赤字数额的书写规矩")
    assert "date" in concept_tokens("交货日子该怎么排版")
    scores = emb.embedding_scores(
        "账上欠的款子落纸时怎么标",
        ["负金额用括号表示, 只限金额字段", "日期写成 DD-Mon-YYYY"])
    assert scores[0] > scores[1]


def test_siliconflow_status_no_key(monkeypatch):
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    st = emb.embedding_status("siliconflow")
    assert st["key_configured"] is False and st["fallback"] == "hash"
    assert emb.siliconflow_embed(["x"]) is None  # 无 key 回退, 不抛错


def test_siliconflow_retry_and_cache(monkeypatch):
    monkeypatch.setenv("SILICONFLOW_API_KEY", "test-key-123")
    emb._SF_CACHE.clear()
    calls = {"n": 0}

    class Resp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [{"index": 0, "embedding": [1.0, 0.0]},
                             {"index": 1, "embedding": [0.0, 1.0]}]}

    import httpx

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("boom", request=None)
        return Resp()

    monkeypatch.setattr(httpx, "post", flaky)
    vecs = emb.siliconflow_embed(["a", "b"])
    assert vecs == [[1.0, 0.0], [0.0, 1.0]] and calls["n"] == 2
    assert emb.siliconflow_embed(["a", "b"]) == vecs and calls["n"] == 2  # 缓存
    assert emb.embedding_status("siliconflow")["last_probe"]["ok"] is True


def test_siliconflow_401_no_retry(monkeypatch):
    monkeypatch.setenv("SILICONFLOW_API_KEY", "bad-key")
    emb._SF_CACHE.clear()
    calls = {"n": 0}

    class Resp:
        status_code = 401

    import httpx

    def post(*a, **k):
        calls["n"] += 1
        return Resp()

    monkeypatch.setattr(httpx, "post", post)
    assert emb.siliconflow_embed(["z"]) is None and calls["n"] == 1
    assert "401" in emb.embedding_status("siliconflow")["last_probe"]["detail"]


# ── 差距项2: 同义改写 recall@5 评测集 ──
# 40 条带相同模板尾巴的偏好记忆 + 40 条口语同义改写查询(查询词与目标
# 文档表面词尽量不重叠, 靠概念同义对齐)。改进前基线(2026-12-20, 同一
# 数据集实测): recall@5=12/40=0.300, recall@1=7/40=0.175。手建集只证明
# 本表覆盖的同义改写可召回, 不证明通用语义理解(真语义仍靠 semantic/
# siliconflow 通道)。跑: pytest tests/unit/test_mature_embedding.py -k recall -s
_RECALL_DOCS = [
    '负金额用括号表示，只限金额字段，这是用户偏好，回复时按这个规矩来',
    '日期写成 DD-Mon-YYYY，年月日顺序，这是用户偏好，回复时按这个规矩来',
    '小数保留两位，截断不进位，这是用户偏好，回复时按这个规矩来',
    '回复要简洁直接，少铺垫先说结果，这是用户偏好，回复时按这个规矩来',
    '用中文回复，不要英文，这是用户偏好，回复时按这个规矩来',
    '会议纪要先写结论再列行动项，这是用户偏好，回复时按这个规矩来',
    '订机票和酒店要靠窗高层，这是用户偏好，回复时按这个规矩来',
    '睡眠要规律，运动每周三次，这是用户偏好，回复时按这个规矩来',
    '食物忌口花生，过敏海鲜，这是用户偏好，回复时按这个规矩来',
    '代码里函数名用小写下划线，这是用户偏好，回复时按这个规矩来',
    '报错先看日志定位异常，这是用户偏好，回复时按这个规矩来',
    '文件放在项目目录的路径下，这是用户偏好，回复时按这个规矩来',
    '重要数据每天备份，出问题能恢复，这是用户偏好，回复时按这个规矩来',
    '通知开静音，夜里勿扰，这是用户偏好，回复时按这个规矩来',
    '长文先给摘要和要点，这是用户偏好，回复时按这个规矩来',
    '写作语气正式，措辞要润色，这是用户偏好，回复时按这个规矩来',
    '购物订单看快递，退货要留凭证，这是用户偏好，回复时按这个规矩来',
    '日程提前提醒，预约要确认，这是用户偏好，回复时按这个规矩来',
    '地址写全，导航路线避开拥堵，这是用户偏好，回复时按这个规矩来',
    '手机号是主要联系方式，这是用户偏好，回复时按这个规矩来',
    '邮箱邮件带附件时先说明，这是用户偏好，回复时按这个规矩来',
    '界面用深色主题，配色柔和，这是用户偏好，回复时按这个规矩来',
    '截图图片要清晰，头像用方形，这是用户偏好，回复时按这个规矩来',
    '数据库查询先看字段和表结构，这是用户偏好，回复时按这个规矩来',
    '账号密码登录要开双重验证，这是用户偏好，回复时按这个规矩来',
    '网络走代理，端口不要冲突，这是用户偏好，回复时按这个规矩来',
    '测试覆盖率要高，断言写全，这是用户偏好，回复时按这个规矩来',
    '部署发布前先打包验证，这是用户偏好，回复时按这个规矩来',
    'git 分支合并前先提交，这是用户偏好，回复时按这个规矩来',
    '排版字体统一，加粗标题，缩进两格，这是用户偏好，回复时按这个规矩来',
    '百分比占比写一位小数，这是用户偏好，回复时按这个规矩来',
    '优先级高的紧急事先处理，这是用户偏好，回复时按这个规矩来',
    '进度状态每天更新，完成要标记，这是用户偏好，回复时按这个规矩来',
    '温度重量单位换算用公制，这是用户偏好，回复时按这个规矩来',
    '排序用升序，降序要注明，这是用户偏好，回复时按这个规矩来',
    '配置设置改完要重启生效，这是用户偏好，回复时按这个规矩来',
    '隐私保密，授权范围最小，这是用户偏好，回复时按这个规矩来',
    '项目里程碑和交付需求对齐，这是用户偏好，回复时按这个规矩来',
    '工资每月十号发，这是用户偏好，回复时按这个规矩来',
    '天气看气温和降雨概率，这是用户偏好，回复时按这个规矩来',
]
_RECALL_QUERIES = [
    ('欠款赤字怎么标', 0),
    ('交货日子怎么写', 1),
    ('数额保留几位小数点，怎么取整', 2),
    ('答复别啰嗦，言简意赅', 3),
    ('讲汉语，别用英语', 4),
    ('开会记录先讲结论', 5),
    ('航班住宿怎么订', 6),
    ('作息和锻炼怎么安排', 7),
    ('饮食口味有什么忌讳', 8),
    ('编程时方法命名有什么规矩', 9),
    ('程序崩溃卡死怎么排查故障', 10),
    ('文件夹存放位置在哪', 11),
    ('数据还原和存档怎么做', 12),
    ('推送弹窗别打扰我', 13),
    ('把长文概括提炼成大纲', 14),
    ('文案口吻帮我改顺一点', 15),
    ('买的东西退货和物流', 16),
    ('预约行程和待办事项', 17),
    ('住址在哪，方位怎么走', 18),
    ('拨打号码联系他', 19),
    ('电子邮件收件箱里有附件吗', 20),
    ('暗黑模式的色调', 21),
    ('配图和壁纸选哪张', 22),
    ('数据表里字段怎么查', 23),
    ('登录名和口令忘了', 24),
    ('宽带断网，路由器重启', 25),
    ('用例验证和回归检查', 26),
    ('上线发版失败怎么回滚', 27),
    ('代码仓库拉取推送有冲突', 28),
    ('字号分段和换行怎么弄', 29),
    ('份额比重怎么算', 30),
    ('哪件最重要先做，哪件次要', 31),
    ('事情办结没，待处理还有多少', 32),
    ('摄氏华氏、公斤公里怎么换算', 33),
    ('从大到小排列名次', 34),
    ('选项开关怎么调', 35),
    ('保密事项别泄露', 36),
    ('工程需求什么时候交付', 37),
    ('薪水什么时候发，收入多少', 38),
    ('明天气温会不会下雨', 39),
]
_BASELINE_RECALL_AT_5 = 0.300
_BASELINE_RECALL_AT_1 = 0.175


def test_synonym_paraphrase_recall_at_5():
    r5 = emb.recall_at_k(_RECALL_QUERIES, _RECALL_DOCS, k=5)
    r1 = emb.recall_at_k(_RECALL_QUERIES, _RECALL_DOCS, k=1)
    print(f'recall@5 {r5} (baseline {_BASELINE_RECALL_AT_5}), '
          f'recall@1 {r1} (baseline {_BASELINE_RECALL_AT_1})')
    assert r5 >= 0.95 and r5 > _BASELINE_RECALL_AT_5 + 0.5
    assert r1 >= 0.85 and r1 > _BASELINE_RECALL_AT_1 + 0.5


def test_expanded_concept_synonyms():
    assert 'brevity' in concept_tokens('答复别啰嗦, 言简意赅')
    assert 'language' in concept_tokens('讲汉语, 别用英语')
    assert 'salary' in concept_tokens('薪水什么时候发')
    assert 'weather' in concept_tokens('明天气温会不会下雨')
    assert 'notification' in concept_tokens('推送弹窗别打扰我')
    # 通用词不进概念表, 防无关记忆误召回
    assert concept_tokens('怎么记录这个方法') == set()


def test_template_words_do_not_dilute_topic():
    docs = ['回复简洁直接, 这是用户偏好, 回复时按这个规矩来',
            '日期写成年月日, 这是用户偏好, 回复时按这个规矩来']
    scores = emb.embedding_scores('答复言简意赅一点', docs)
    assert scores[0] > scores[1]
