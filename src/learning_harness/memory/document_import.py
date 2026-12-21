# -*- coding: utf-8 -*-
"""document_import — 文档入记忆图(吸收批次 F, Cognee 思想)。

借 Cognee(文档 → 知识图谱)的思想, 不借代码: 把 md/txt 文档按
标题/段落切分, 每块脱敏后作为候选经自动学习合同准入(用户显式
导入 = user_confirmed, 与团队惯例库导入同一纪律: 只进 E1 试用,
不继承"已验证"效力, 文档写了不等于对), 同时在经验图建
document 节点与块节点, 块 derived_from 文档、准入记忆
derived_from 块 —— 来源可追溯, 图检索可沿关系扩展到相关经验。

安全纪律: 密钥/PII 先脱敏为 [REDACTED] 再入候选与图摘要;
脱敏后仍命中投毒扫描(注入指令等)的块整块跳过不保存;
高风险指示由合同照常拒绝。大小/块数有界, 防大文件刷爆记忆。
"""
from __future__ import annotations

import hashlib
import os
import re

from ..governance import contract as contract_mod

MAX_DOC_CHARS = 200_000
MAX_CHUNKS = 100
CHUNK_MAX_CHARS = 800
ALLOWED_SUFFIXES = (".md", ".markdown", ".txt")
_HEADING = re.compile(r"^#{1,6}\s+(.*)$")


def document_id(name: str, text: str) -> str:
    digest = hashlib.sha256(
        f"{name}\0{text}".encode("utf-8")).hexdigest()[:16]
    return f"doc:{digest}"


def split_document(text: str, max_chars: int = CHUNK_MAX_CHARS) -> list[dict]:
    """按 Markdown 标题分节、段落打包切分(Windows 换行归一)。

    返回 [{heading, text}]; 超长段落硬切; 空块丢弃。"""
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    sections: list[tuple[str, list[str]]] = [("", [])]
    for line in normalized.split("\n"):
        m = _HEADING.match(line.strip())
        if m:
            sections.append((m.group(1).strip()[:120], []))
        else:
            sections[-1][1].append(line)
    chunks: list[dict] = []
    for heading, lines in sections:
        paragraphs = [p.strip() for p in
                      re.split(r"\n\s*\n", "\n".join(lines)) if p.strip()]
        buf = ""
        for para in paragraphs:
            pieces = [para[i:i + max_chars]
                      for i in range(0, len(para), max_chars)] \
                if len(para) > max_chars else [para]
            for piece in pieces:
                if buf and len(buf) + len(piece) + 1 > max_chars:
                    chunks.append({"heading": heading, "text": buf})
                    buf = piece
                else:
                    buf = f"{buf}\n{piece}" if buf else piece
        if buf.strip():
            chunks.append({"heading": heading, "text": buf.strip()})
    return [c for c in chunks if c["text"].strip()][:MAX_CHUNKS]


def chunk_candidate(name: str, doc_id: str, index: int, chunk: dict) -> dict:
    """一块文档 → 合同候选(脱敏后)。调用方负责提交与图节点。"""
    from .advanced import redact_text
    from .retriever import ordered_subject_terms
    heading = chunk.get("heading") or ""
    content = redact_text(chunk["text"])[:CHUNK_MAX_CHARS]
    title = f"文档《{name}》" + (f" · {heading}" if heading
                                 else f" · 第 {index + 1} 段")
    keywords = ordered_subject_terms(f"{name} {heading}", limit=8)
    return {
        "type": "convention",
        "title": title[:200],
        "content": content,
        "scope": {"keywords": keywords or [name[:40]]},
        "evidence_refs": [f"{doc_id}:{index}"],
        "evidence_level": "E1",
    }


def import_document(graph, submit, *, name: str, text: str,
                    publish: bool = True) -> dict:
    """导入一篇文档: 切分 → 脱敏/投毒扫描 → 合同准入 → 入经验图。

    graph: ExperienceGraph; submit(candidate) -> 处置 list(合同)。
    publish=False 只预览切分与候选, 不提交不建图。"""
    from .advanced import redact_text, scan_poison
    name = os.path.basename(str(name or "未命名文档").strip()) or "未命名文档"
    text = str(text or "")
    if len(text) > MAX_DOC_CHARS:
        raise ValueError(
            f"文档太长({len(text)} 字符 > {MAX_DOC_CHARS}), 请拆分后再导入")
    if not text.strip():
        raise ValueError("文档是空的, 没有可导入的内容")
    doc_id = document_id(name, text)
    chunks = split_document(text)
    results = []
    published = rejected = skipped = 0
    doc_node = None
    if publish:
        doc_node = graph.upsert_node(
            "document", doc_id, title=name,
            summary=redact_text(text[:500]), outcome="imported",
            payload={"document_id": doc_id, "name": name,
                     "chunks": len(chunks)})
    for index, chunk in enumerate(chunks):
        candidate = chunk_candidate(name, doc_id, index, chunk)
        findings = scan_poison(
            f"{candidate['title']}\n{candidate['content']}")
        if findings:
            # 脱敏后仍有投毒/注入: 整块跳过, 原文不进记忆也不进图
            skipped += 1
            results.append({"index": index, "title": candidate["title"],
                            "status": "skipped_unsafe",
                            "reason_codes": [contract_mod.DOCUMENT_REJECTED],
                            "kinds": sorted({f["kind"] for f in findings})})
            continue
        disposition = None
        memory_id = ""
        if publish:
            disposition = submit(candidate)
            first = disposition[0] if disposition else {}
            if first.get("status") == "monitored":
                published += 1
                memory_id = first.get("memory_item_id", "")
            elif first.get("status") == "merged_support":
                published += 1
                memory_id = first.get("duplicate_of", "")
            else:
                rejected += 1
            chunk_node = graph.upsert_node(
                "document", f"{doc_id}:{index}",
                title=candidate["title"], summary=candidate["content"],
                outcome="chunk",
                payload={"document_id": doc_id, "chunk_index": index,
                         "heading": chunk.get("heading", ""),
                         "memory_id": memory_id,
                         "status": (disposition[0].get("status")
                                    if disposition else "")})
            if doc_node:
                graph.add_edge(chunk_node, doc_node, "derived_from",
                               reason_code=contract_mod.DOCUMENT_IMPORTED)
            if memory_id:
                graph.sync_from_db()
                from ..learning.experience_graph import node_id
                mem_node = node_id("experience", memory_id, graph.namespace)
                skill_node = node_id("skill", memory_id, graph.namespace)
                known = {n["id"] for n in graph.nodes()}
                target = mem_node if mem_node in known else (
                    skill_node if skill_node in known else "")
                if target:
                    graph.add_edge(target, chunk_node, "derived_from",
                                   reason_code=contract_mod.DOCUMENT_IMPORTED)
        results.append({"index": index, "title": candidate["title"],
                        "candidate": candidate if not publish else None,
                        "disposition": disposition,
                        "memory_id": memory_id,
                        "reason_codes": [contract_mod.DOCUMENT_IMPORTED]
                        if memory_id else []})
    return {"document_id": doc_id, "name": name, "chunks": len(chunks),
            "published": published, "rejected": rejected,
            "skipped_unsafe": skipped, "results": results,
            "plain": (f"文档《{name}》切成 {len(chunks)} 段, {published} 段"
                      f"已通过合同进入试用记忆并入经验图"
                      + (f", {skipped} 段因安全扫描跳过" if skipped else "")
                      + (f", {rejected} 段被合同拒绝" if rejected else ""))}
