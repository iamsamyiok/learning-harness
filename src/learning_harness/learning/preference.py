# -*- coding: utf-8 -*-
"""preference — 普通对话偏好自动学习(差距项2)。

从用户聊天文本里识别显式偏好/纠正("以后回复简洁点""记住我不吃辣"
"日期都用 ISO 格式""不要用英文"), 产出 preference 候选 dict, 再经
现有自动学习合同准入——不新开后门, 不绕过 governance/contract.py:

    candidates = extract_preference_candidates(user_text)
    results = admit_preference_candidates(
        candidates, proposals=h.proposals, memory=h.memory,
        governance=h.governance, namespace=h.namespace)

准入路径与 sdk.import_conventions 相同: ProposalService(contract 模式)
+ context={"passed": None, "outcome": "user_confirmed"}。preference 型
在 memory/typing.py 中 allow_user_confirmed=True——用户亲口说出的偏好
本身就是确认, 无需确定性验收; 但投毒/密钥/PII 扫描、高风险内容、宽
范围、冲突判定照常由合同执行, 准入后只是 E1 试用记忆(monitored),
靠后续已验证成功晋级。证据引用是用户原话的哈希引用 chat:<sha256前12位>,
不是伪造的轨迹编号; ProposalService 的 valid_refs 只认这批引用。

集成点说明(父级接 api/chat 时): 在 chat_turn 收到用户消息后、执行前
调用 learn_preferences_from_text(...) 即可; 本模块不改 api/app.py 与
run_service。强显式偏好(以后/今后/记住/都用/叫我)scope.core=True,
晋级 active 后常驻注入; 试用期仍走普通相关性检索, 不绕过试用纪律。

误报防护(宁漏勿错学): 一次性指令(这次/暂时)、假设句(如果/假如)、
纯疑问、第三人称转述、含密钥/手机号/邮箱等敏感值的句子都不产出候选;
裸"不要/改成"必须带偏好领域词(语言/格式/表格/表情……)才算长期偏好,
"不要删除那个文件"是当次任务约束, 不学。
"""
from __future__ import annotations

import copy
import hashlib
import re

from ..memory.retriever import CONCEPTS, concept_tokens, ordered_subject_terms

# 概念 → 中文标题标签(标题必须中文且可区分, 同域不同偏好不被新颖性合并)
_CONCEPT_LABELS = [
    ("brevity", "回复简洁程度"), ("language", "回复语言"), ("date", "日期"),
    ("time", "时间"), ("money", "金额"), ("salary", "薪资"), ("decimal", "小数"),
    ("ratio", "比例"), ("format", "格式排版"), ("writing", "写作语气"),
    ("summary", "摘要"), ("food", "饮食"), ("health", "健康作息"),
    ("travel", "出行"), ("meeting", "会议"), ("schedule", "日程提醒"),
    ("notification", "通知"), ("color", "配色主题"), ("image", "图片"),
    ("media", "音视频"), ("code", "代码"), ("git", "代码仓库"),
    ("test", "测试"), ("deploy", "发布部署"), ("database", "数据库"),
    ("config", "配置"), ("privacy", "隐私"), ("auth", "账号安全"),
    ("account", "账号"), ("name", "称呼"), ("email", "邮件"),
    ("phone", "电话"), ("location", "地址位置"), ("shopping", "购物"),
    ("document", "文档"), ("project", "项目"), ("weather", "天气"),
    ("backup", "备份"), ("network", "网络"), ("api", "接口"),
    ("error_log", "报错排查"), ("csv_table", "表格"), ("order", "排序"),
    ("priority", "优先级"), ("status", "进度状态"), ("unit", "单位"),
    ("boolean", "真假写法"), ("version", "版本"), ("path", "文件路径"),
    ("url", "链接"), ("encoding", "编码"), ("file_size", "文件大小"),
    ("duration", "时长"), ("json_data", "结构化数据"),
]

# 裸禁止/改成要命中的偏好领域词(概念表之外补风格词)
_STYLE_WORDS = {
    "表情", "emoji", "敬语", "废话", "铺垫", "开头", "结尾", "列表", "括号",
    "颜色", "字体", "简洁", "详细", "正式", "口语", "称呼", "标题", "分段",
    "换行", "加粗", "斜体", "下划线", "缩进", "对齐", "辣", "花生", "海鲜",
    "香菜", "葱", "蒜", "酒", "咖啡", "茶",
}

_FUTURE = re.compile(r"以后|今后|往后|从现在起|从今以后|下次开始|每次都|总是|一律")
_REMEMBER = re.compile(r"记住|记一下|别忘了|牢记|记着")
_CALL_ME = re.compile(r"叫我|称呼我|喊我|call me", re.I)
_PREFER = re.compile(
    r"我(更)?喜欢|我偏好|我习惯|我不喜欢|我讨厌|我不吃|我吃素|我是素食"
    r"|我对.{1,8}过敏|忌口|过敏|不吃辣|i (?:really )?(?:prefer|like|love|hate)\b", re.I)
# 裸"改成/换成"还要带格式类主题才算长期偏好("把标题改成红色"是当次任务)
_CHANGE_TOPIC = re.compile(r"格式|写法|样式|排版|单位|语言|中文|英文|小数|日期|金额|字体|颜色")
_USE_GENERAL = re.compile(r"都用|统一用|一律用|全都用|都改成|统一改成|都换成|统一换成")
_CHANGE = re.compile(r"改用|换成|改成|改为|换为")
_PROHIBIT = re.compile(r"不要|别再|禁止|不许|避免|少用|不用|别用|别")
_CORRECT = re.compile(r"纠正|更正|你记错|应该是|正确的是|不是.{1,20}?(?:而是|是)")
_ENGLISH = re.compile(
    r"from now on|always|never|remember (?:that|to)|don'?t use|do not use", re.I)

_ONE_OFF = re.compile(r"这次|这一次|本次|暂时|临时|今天先|这次先")
_HYPOTHETICAL = re.compile(r"如果|假如|要是|万一|假设")
_THIRD_PARTY = re.compile(r"^(他|她|他们|同事|朋友|老板|客户)(说|让|要求|喜欢|不喜欢)")
_QUESTION = re.compile(r"吗|呢|能不能|可不可以|是不是")
_WH_QUESTION = re.compile(r"什么|怎么|为什么|哪[个些里]")
# 敏感值: 密钥赋值/长数字串/邮箱——不产出候选(合同投毒扫描也会拒, 这里先拦)
# 数字串不用 \b: 中文与数字同为 \w, "是138..." 处没有词边界
_SECRET_VALUE = re.compile(
    r"(?:api[_ ]?key|密钥|密码|token|口令)\s*[:：=是]?\s*[A-Za-z0-9_\-]{6,}"
    r"|(?<!\d)1[3-9]\d{9}(?!\d)|\d{15,}"
    r"|[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", re.I)
_GENERIC_CONTENT = {"这样", "就这样", "那个", "这个", "那样", "如此", "它", "他", "她"}


def _domain_hit(segment: str) -> bool:
    return bool(concept_tokens(segment)) or any(
        w in segment.lower() for w in _STYLE_WORDS)


def _classify(segment: str, sentence_strong: bool,
              prefer_context: bool = False) -> tuple[str, float] | None:
    """返回 (触发类型, 置信度) 或 None。强显式 > 偏好陈述 > 裸禁止/改成。"""
    if _FUTURE.search(segment):
        return "future", 0.9
    if _REMEMBER.search(segment):
        return "remember", 0.9
    if _CALL_ME.search(segment):
        return "call_me", 0.9
    if _USE_GENERAL.search(segment):
        return "use_general", 0.85
    if _PREFER.search(segment):
        return "prefer_statement", 0.75
    if _ENGLISH.search(segment) and _domain_hit(segment):
        return "english", 0.8
    if _CORRECT.search(segment) and (_domain_hit(segment) or sentence_strong):
        return "correction", 0.7
    if _CHANGE.search(segment) and (_CHANGE_TOPIC.search(segment)
                                     or sentence_strong):
        return "change", 0.65
    if _PROHIBIT.search(segment) and (_domain_hit(segment) or sentence_strong):
        return "prohibition", 0.65
    if (len(segment) >= 3 and _domain_hit(segment)
            and (sentence_strong or (prefer_context and re.match(
                r"^(少|多|更|也|还|不要|别)", segment)))):
        # "记住:我不吃辣,回复用中文" 后半句继承强触发语境(须带领域词,
        # 否则"都用中文写报告,数据放桌上"后半句会被误学)
        return "inherited", 0.7
    return None


def _clean(segment: str) -> str:
    s = segment.strip(" \t\r\n:：,，、;；。")
    s = re.sub(r"^(请|麻烦你?|帮我)?(记住|记一下|别忘了|牢记|记着)"
               r"(这个|这条|这一点)?[:：,，]?\s*", "", s)
    s = re.sub(r"^(这个|这条)[:：]\s*", "", s)
    s = re.sub(r"^(请|麻烦你?)\s*", "", s)
    s = re.sub(r"[吧啊呀哦]+$", "", s)
    return s.strip()


def _meaningful(content: str) -> bool:
    core = re.sub(r"以后|今后|往后|每次都|总是|一律|记住|都用|不要|改成|换成",
                  "", content).strip("的了是,，、:： ")
    return len(core) >= 2 and core not in _GENERIC_CONTENT


def _title(content: str) -> str:
    hits = concept_tokens(content)
    label = next((zh for cid, zh in _CONCEPT_LABELS if cid in hits), "个人偏好")
    snippet = re.sub(r"^(以后|今后|往后|每次都|总是|一律|都)\s*", "", content)
    snippet = snippet[:14].strip("，,、:： ")
    return f"偏好：{label}·{snippet}" if snippet else f"偏好：{label}"


def _scope_keywords(content: str) -> list[str]:
    # 只收概念表面词/风格词/英文实词: 跨词 bigram(后回/要用)进 scope
    # 只会让无关目标误命中适用范围
    terms: list[str] = []
    low = content.lower()
    for en, zh in CONCEPTS.values():
        for word in (*zh, *en):
            if word in low and word not in terms and (
                    len(word) >= 3 or any("\u4e00" <= c <= "\u9fff" for c in word)):
                terms.append(word)
    for word in sorted(_STYLE_WORDS | {"叫我", "称呼我"}):
        if word in low and word not in terms:
            terms.append(word)
    for word in re.findall(r"[a-z][a-z0-9]{1,}", low):
        if word not in terms and word not in {
                "from", "now", "always", "never", "remember", "the", "and",
                "no", "on", "in", "to", "me", "my", "use"}:
            terms.append(word)
    if not terms:
        terms = [t for t in ordered_subject_terms(content, limit=6)
                 if t[0] not in "以今记不别都"]
    return terms[:10]


def _candidate(content: str, kind: str, confidence: float,
               namespace: str | None) -> dict:
    ref = "chat:" + hashlib.sha256(
        re.sub(r"\s+", "", content).encode("utf-8")).hexdigest()[:12]
    scope: dict = {"keywords": _scope_keywords(content) or [content[:8]]}
    if kind in ("future", "remember", "call_me", "use_general", "english"):
        scope["core"] = True  # 强显式偏好晋级后常驻; 试用期不绕过检索
    if namespace:
        scope["namespace"] = namespace
    return {
        "type": "preference",
        "title": _title(content),
        "content": content if content.endswith(("。", ".", "！", "!")) else content + "。",
        "scope": scope,
        "evidence_refs": [ref],
        "evidence_level": "E1",
        "source": "chat_preference",
        "trigger": kind,
        "confidence": confidence,
    }


def extract_preference_candidates(text: str,
                                  namespace: str | None = None) -> list[dict]:
    """从用户聊天文本抽取偏好/纠正候选(不落盘、不准入)。

    每条候选可直接进 ProposalService(contract 模式)或
    admit_preference_candidates; 无显式偏好时返回 []。"""
    if not text or not str(text).strip():
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for sentence in re.split(r"[。！？!?；;\n]+", str(text)):
        sentence = sentence.strip()
        if not sentence or len(sentence) > 300:
            continue
        if _HYPOTHETICAL.search(sentence) or _THIRD_PARTY.search(sentence):
            continue
        if _SECRET_VALUE.search(sentence):
            continue
        strong = bool(_FUTURE.search(sentence) or _REMEMBER.search(sentence)
                      or _USE_GENERAL.search(sentence))
        prefer_context = bool(_PREFER.search(sentence))
        if _ONE_OFF.search(sentence) and not _FUTURE.search(sentence):
            continue
        # 疑问句不学:"你记住我喜欢什么吗"是询问;"以后能简洁点吗"是
        # 礼貌式偏好请求, 保留; 什么/怎么类除非带都用/不要等明确指令
        if _WH_QUESTION.search(sentence) and not (
                _USE_GENERAL.search(sentence) or _PROHIBIT.search(sentence)):
            continue
        if _QUESTION.search(sentence) and not _FUTURE.search(sentence):
            continue
        pending: dict | None = None  # 同句"不要X,改用Y"合并为一条
        for segment in re.split(r"[,，、]+", sentence):
            segment = segment.strip()
            if len(segment) < 3:
                continue
            if _SECRET_VALUE.search(segment):
                continue
            classified = _classify(segment, strong, prefer_context)
            if classified is None:
                continue
            kind, confidence = classified
            content = _clean(segment)
            if not _meaningful(content):
                continue
            if (pending is not None and kind in ("change", "inherited")
                    and re.match(r"^(改用|换成|改成|改为|换为|要|而是|少|多|更|也|还)",
                                 segment)):
                pending["content"] = pending["content"].rstrip("。") + "，" + content + "。"
                pending["title"] = _title(pending["content"])
                pending["scope"]["keywords"] = _scope_keywords(pending["content"])
                continue
            candidate = _candidate(content, kind, confidence, namespace)
            key = re.sub(r"\s+", "", candidate["content"])
            if key in seen:
                pending = None
                continue
            seen.add(key)
            out.append(candidate)
            pending = candidate
    return out


def admit_preference_candidates(candidates: list[dict], *, proposals, memory,
                                governance=None, namespace: str = "default",
                                run_id: str = "chat-preference") -> list[dict]:
    """经现有合同路径准入偏好候选(见模块 docstring 的集成说明)。

    proposals/memory/governance 传 Harness 上的同名对象; 返回
    ProposalService.submit 的处置摘要列表(monitored/rejected/
    merged_support 等, 带 reason_codes)。候选为空返回 []。"""
    if not candidates:
        return []
    from .proposals import ProposalService
    batch = copy.deepcopy(candidates)
    refs = {ref for cand in batch for ref in cand.get("evidence_refs", [])}
    service = ProposalService(proposals, memory, valid_refs=refs,
                              learning_mode="contract", governance=governance)
    return service.submit(
        {"observations": [], "proposals": batch}, run_id=run_id,
        context={"passed": None, "outcome": "user_confirmed",
                 "namespace": namespace or "default"})


def learn_preferences_from_text(text: str, *, proposals, memory,
                                governance=None, namespace: str = "default",
                                run_id: str = "chat-preference") -> dict:
    """抽取 + 准入一步完成; 返回 {candidates, results}。"""
    candidates = extract_preference_candidates(text, namespace=namespace)
    results = admit_preference_candidates(
        candidates, proposals=proposals, memory=memory,
        governance=governance, namespace=namespace, run_id=run_id)
    return {"candidates": candidates, "results": results}


__all__ = ["extract_preference_candidates", "admit_preference_candidates",
           "learn_preferences_from_text"]
