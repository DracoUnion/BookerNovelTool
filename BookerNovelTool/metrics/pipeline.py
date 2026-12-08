#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""四档指标聚合管线。

C/D 档为 LLM 指标，计算较慢；在每个指标/章前输出名称，
并用 tqdm 进度条反馈整体计算进度（进度条写入 stderr，不干扰报告输出）。

并发策略（按计算密集度区分）：

* A/B 档（规则/统计，jieba 分词为纯 Python CPU 密集）：按章在
  `ProcessPoolExecutor` 子进程中并发，规避 GIL 并发开销。
* C/D 档（LLM 调用，I/O 密集）：按章在 `ThreadPoolExecutor` 子线程中并发。

最后再将各章结果汇总为一份报告；单文本（无章节）时保持全文串行计算。
"""

import logging
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from typing import Callable, Dict, Iterable, List, Optional, Set

from tqdm import tqdm

from . import (
    a_lexical, a_patterns, a_phonetic, a_punctuation, a_text_stats,
    b_cohesion, b_lexicon, b_pos_syntax, b_readability, b_similarity,
    b_topic_network,
)
from .common import Budget, tokenize
from . import (
    d_coref, d_description, d_dialogue, d_readability, d_rhetoric,
    d_scene, d_sentiment, d_similarity, d_topic, d_viewpoint,
)

logger = logging.getLogger(__name__)

# 按章并发的默认线程/进程数（LLM/重型指标为 I/O 密集，适度并发即可）
DEFAULT_WORKERS = 4


def _progress(names: List[str], tier_label: str) -> Iterable[str]:
    """逐个指标先输出指标名称，并展示整体计算进度条。"""
    for name in tqdm(names, desc=tier_label, unit="指标"):
        logger.info(f"{tier_label}：计算指标 {name}")
        yield name


def _model_dump(value):
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if isinstance(value, dict):
        return {k: _model_dump(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_model_dump(v) for v in value]
    return value


def _cascade_dump(result):
    return _model_dump({
        "value": result.value,
        "source": result.source,
        "confidence": result.confidence,
        "rule_value": result.rule_value,
        "llm_value": result.llm_value,
        "agreement": result.agreement,
        "reason": result.reason,
        "meta": result.meta,
    })


# ──── 报告汇总 ────


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _merge_field(vals) -> object:
    """合并多个章节同一字段的值。

    规则：int 求和（计数类）；float 取平均（比率/统计类，含分布字典
    中的 mean/std 等）；list 延展；dict 递归合并；否则取最后一个非空值。
    """
    vals = [v for v in vals if v is not None]
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    if all(_is_number(v) for v in vals):
        if all(isinstance(v, int) for v in vals):
            return sum(vals)
        return sum(vals) / len(vals)
    if all(isinstance(v, list) for v in vals):
        out = []
        for v in vals:
            out.extend(v)
        return out
    if all(isinstance(v, dict) for v in vals):
        return _merge_dicts(vals)
    return vals[-1]


def _merge_dicts(dicts: List[dict]) -> dict:
    keys: Set[str] = set()
    for d in dicts:
        keys.update(d.keys())
    out = {}
    for k in keys:
        vals = [d.get(k) for d in dicts if k in d and d.get(k) is not None]
        out[k] = _merge_field(vals)
    return out


def _merge_reports(reports: List[dict]) -> dict:
    """把多个章节的分析报告汇总为一份。"""
    if not reports:
        return {}
    if len(reports) == 1:
        return reports[0]
    keys: Set[str] = set()
    for r in reports:
        keys.update(r.keys())
    out = {}
    for k in keys:
        vals = [r.get(k) for r in reports if k in r and r.get(k) is not None]
        out[k] = _merge_field(vals)
    return out


# ──── 单章计算（在子进程/子线程中执行）────


def _ab_one_chapter(
    chapter: str,
    title: Optional[str],
    *,
    use_pos: bool,
    use_lexicon: bool,
    use_topic: bool,
    use_cohesion: bool,
    use_phonetic: bool,
    max_nlp_chars: Optional[int],
) -> dict:
    """对单章计算全部 A+B 档指标（可 pickle，供进程池调用）。"""
    out: dict = {
        "a_text": a_text_stats.compute(chapter, [chapter]),
        "a_punct": a_punctuation.compute(chapter),
        "a_lexical": a_lexical.compute(chapter),
        "a_patterns": a_patterns.compute(chapter, [title] if title else None),
        "b_readability": b_readability.compute(chapter),
    }
    if use_phonetic:
        out["a_phonetic"] = a_phonetic.compute(chapter)
    if use_pos:
        out["b_pos_syntax"] = b_pos_syntax.compute(chapter, max_nlp_chars)
    if use_lexicon:
        out["b_lexicon"] = b_lexicon.compute(chapter)
    if use_topic:
        out["b_topic_network"] = b_topic_network.compute(
            chapter, [b_topic_network.content_tokens(chapter)], [chapter]
        )
    if use_cohesion:
        out["b_cohesion"] = b_cohesion.compute(chapter, use_entity=use_pos)
    return out


def _c_one_chapter(
    chapter: str,
    title: Optional[str],
    *,
    agent,
    budget: Budget,
    enable: Optional[Set[str]],
) -> dict:
    """对单章计算 C 档 LLM 语义指标（线程池调用）。"""
    enable = enable or {"rhetoric", "description", "narrative", "style"}
    out: dict = {}
    calls = {
        "rhetoric": agent.analyze_rhetoric,
        "description": agent.analyze_description,
        "narrative": agent.analyze_narrative,
        "style": agent.analyze_style,
    }
    for name in calls:
        if name not in enable:
            continue
        if not budget.can_call():
            break
        budget.consume()
        try:
            out[name] = _model_dump(calls[name](chapter))
        except Exception as error:
            out[name] = {"error": str(error)}
    return out


def _d_one_chapter(
    chapter: str,
    title: Optional[str],
    *,
    metrics_llm,
    budget: Budget,
    ctx: Optional[dict],
    enable: Optional[Set[str]],
) -> dict:
    """对单章计算 D 档级联指标（线程池调用）。"""
    enable = enable or {
        "sentiment", "topic", "rhetoric", "coref", "viewpoint",
        "scene", "dialogue", "description", "readability",
    }
    fns = {
        "sentiment": d_sentiment.compute,
        "topic": d_topic.compute,
        "rhetoric": d_rhetoric.compute,
        "coref": d_coref.compute,
        "viewpoint": d_viewpoint.compute,
        "scene": d_scene.compute,
        "dialogue": d_dialogue.compute,
        "description": d_description.compute,
        "readability": d_readability.compute,
    }
    out: dict = {}
    for name in fns:
        if name not in enable:
            continue
        fn = fns[name]
        try:
            out[name] = _cascade_dump(fn(metrics_llm, chapter, budget, ctx))
        except Exception as error:
            out[name] = {"error": str(error)}
    return out


# ──── 并发驱动 ────


def _run_per_chapter(
    fn: Callable,
    chapters_text: List[str],
    titles: Optional[List[str]],
    workers: Optional[int],
    use_process: bool,
    *args,
    **kwargs,
) -> List[Optional[dict]]:
    """在子进程或子线程池中对每章并发执行 fn，返回按原始顺序排列的结果。

    `use_process=True` 时使用 ProcessPoolExecutor（CPU 密集，规避 GIL）；
    否则使用 ThreadPoolExecutor（I/O 密集 LLM 调用）。
    """
    n = len(chapters_text)
    workers = max(1, min(workers or DEFAULT_WORKERS, n))
    results: List[Optional[dict]] = [None] * n
    Executor = ProcessPoolExecutor if use_process else ThreadPoolExecutor
    with Executor(max_workers=workers) as ex:
        futures = {}
        for i, chapter in enumerate(chapters_text):
            title = titles[i] if titles and i < len(titles) else None
            fut = ex.submit(fn, chapter, title, *args, **kwargs)
            futures[fut] = i
        for fut in as_completed(futures):
            i = futures[fut]
            try:
                results[i] = fut.result()
            except Exception as error:  # 单章失败不应拖垮整本书
                logger.error(f"第 {i + 1} 章分析失败：{error}")
                results[i] = {}
    return [r for r in results if r is not None]


def compute_ab(
    text: str,
    chapters_text: Optional[List[str]] = None,
    titles: Optional[List[str]] = None,
    *,
    use_pos: bool = True,
    use_lexicon: bool = True,
    use_topic: bool = False,
    use_cohesion: bool = False,
    use_phonetic: bool = False,
    max_nlp_chars: Optional[int] = None,
    workers: Optional[int] = None,
) -> dict:
    """计算 A+B 档指标；重型 B 指标按开关启用。

    chapters_text 非空时，按章在 `ProcessPoolExecutor` 子进程中并发计算并汇总。
    单文本时保持全文串行计算。
    """
    if chapters_text:
        results = _run_per_chapter(
            _ab_one_chapter, chapters_text, titles, workers, True,
            use_pos=use_pos, use_lexicon=use_lexicon,
            use_topic=use_topic, use_cohesion=use_cohesion,
            use_phonetic=use_phonetic, max_nlp_chars=max_nlp_chars,
        )
        return _merge_reports(results)

    out = {
        "a_text": a_text_stats.compute(text, chapters_text),
        "a_punct": a_punctuation.compute(text),
        "a_lexical": a_lexical.compute(text),
        "a_patterns": a_patterns.compute(text, titles),
        "b_readability": b_readability.compute(text),
    }
    if use_phonetic:
        out["a_phonetic"] = a_phonetic.compute(text)
    if use_pos:
        out["b_pos_syntax"] = b_pos_syntax.compute(text, max_nlp_chars)
    if use_lexicon:
        out["b_lexicon"] = b_lexicon.compute(text)
    if use_topic:
        chapters_tokens = [
            b_topic_network.content_tokens(chapter)
            for chapter in (chapters_text or [])
        ]
        out["b_topic_network"] = b_topic_network.compute(
            text, chapters_tokens or None, chapters_text
        )
    if use_cohesion:
        out["b_cohesion"] = b_cohesion.compute(text, use_entity=use_pos)
    return out


def compute_c(
    agent,
    text: str,
    budget: Budget,
    enable: Optional[Set[str]] = None,
    workers: Optional[int] = None,
) -> dict:
    """计算 C 档 LLM 语义指标（全文串行；按章并发见 compute_c_chapters）。"""
    enable = enable or {"rhetoric", "description", "narrative", "style"}
    out = {}
    calls = {
        "rhetoric": agent.analyze_rhetoric,
        "description": agent.analyze_description,
        "narrative": agent.analyze_narrative,
        "style": agent.analyze_style,
    }
    names = [name for name in calls if name in enable]
    for name in _progress(names, "C 档 LLM 指标"):
        if not budget.can_call():
            break
        budget.consume()
        try:
            out[name] = _model_dump(calls[name](text))
        except Exception as error:
            out[name] = {"error": str(error)}
    return out


def compute_c_chapters(
    agent,
    chapters_text: List[str],
    budget: Budget,
    enable: Optional[Set[str]] = None,
    workers: Optional[int] = None,
) -> dict:
    """按章并发计算 C 档（线程池，LLM 调用 I/O 密集），再汇总。"""
    enable = enable or {"rhetoric", "description", "narrative", "style"}
    results = _run_per_chapter(
        _c_one_chapter, chapters_text, None, workers, False,
        agent, budget, enable,
    )
    return _merge_reports(results)


def compute_d(
    text: str,
    budget: Budget,
    metrics_llm=None,
    ctx: Optional[dict] = None,
    enable: Optional[Set[str]] = None,
    workers: Optional[int] = None,
) -> dict:
    """计算 D 档规则 + LLM 级联指标（全文串行；按章并发见 compute_d_chapters）。"""
    enable = enable or {
        "sentiment", "topic", "rhetoric", "coref", "viewpoint",
        "scene", "dialogue", "description", "readability",
    }
    fns = {
        "sentiment": d_sentiment.compute,
        "topic": d_topic.compute,
        "rhetoric": d_rhetoric.compute,
        "coref": d_coref.compute,
        "viewpoint": d_viewpoint.compute,
        "scene": d_scene.compute,
        "dialogue": d_dialogue.compute,
        "description": d_description.compute,
        "readability": d_readability.compute,
    }
    out = {}
    names = [name for name in fns if name in enable]
    for name in _progress(names, "D 档级联指标"):
        fn = fns[name]
        try:
            out[name] = _cascade_dump(fn(metrics_llm, text, budget, ctx))
        except Exception as error:
            out[name] = {"error": str(error)}
    return out


def compute_d_chapters(
    text: str,
    chapters_text: List[str],
    budget: Budget,
    metrics_llm=None,
    ctx: Optional[dict] = None,
    enable: Optional[Set[str]] = None,
    workers: Optional[int] = None,
) -> dict:
    """按章并发计算 D 档（线程池，LLM 调用 I/O 密集），再汇总。"""
    enable = enable or {
        "sentiment", "topic", "rhetoric", "coref", "viewpoint",
        "scene", "dialogue", "description", "readability",
    }
    results = _run_per_chapter(
        _d_one_chapter, chapters_text, None, workers, False,
        metrics_llm, budget, ctx, enable,
    )
    return _merge_reports(results)


def compute_style_similarity(
    a: str,
    b: str,
    budget: Optional[Budget] = None,
    force_embedding: bool = False,
) -> dict:
    """计算 B 档规则相似度及 D 档可选 embedding 增强。"""
    budget = budget or Budget(max_calls=0)
    return d_similarity.compute(a, b, budget, force_embedding)


def compute_report(
    text: str,
    *,
    agent=None,
    chapters_text: Optional[List[str]] = None,
    titles: Optional[List[str]] = None,
    tier: str = "all",
    budget: Optional[Budget] = None,
    baseline: Optional[str] = None,
    use_pos: bool = True,
    use_lexicon: bool = True,
    use_topic: bool = False,
    use_cohesion: bool = False,
    use_phonetic: bool = False,
    max_nlp_chars: Optional[int] = None,
    workers: Optional[int] = None,
) -> dict:
    """按档位生成完整评价报告。

    chapters_text 非空时：
      * A/B 档用 ProcessPoolExecutor 按章并发（CPU 密集，规避 GIL）；
      * C/D 档用 ThreadPoolExecutor 按章并发（LLM 调用，I/O 密集）；
      * 最后再汇总为一份报告。
    单文本（无章节）时保持全文串行计算。
    """
    budget = budget or Budget()
    report = {}
    if tier in ("ab", "all"):
        report["ab"] = compute_ab(
            text, chapters_text, titles,
            use_pos=use_pos, use_lexicon=use_lexicon,
            use_topic=use_topic, use_cohesion=use_cohesion,
            use_phonetic=use_phonetic, max_nlp_chars=max_nlp_chars,
            workers=workers,
        )
    if tier in ("c", "all"):
        if agent:
            if chapters_text:
                report["c"] = compute_c_chapters(
                    agent, chapters_text, budget,
                    workers=workers,
                )
            else:
                report["c"] = compute_c(agent, text, budget)
        else:
            report["c"] = {}
    if tier in ("d", "all"):
        if chapters_text:
            report["d"] = compute_d_chapters(
                text, chapters_text, budget,
                metrics_llm=agent.llm if agent else None,
                workers=workers,
            )
        else:
            report["d"] = compute_d(
                text, budget, agent.llm if agent else None,
            )
    if baseline is not None:
        report["similarity"] = compute_style_similarity(text, baseline, budget)
    report["budget"] = {"max_calls": budget.max_calls, "calls": budget.calls}
    return report
