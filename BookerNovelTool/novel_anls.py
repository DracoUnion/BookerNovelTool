import os
from os import path
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional

import json_repair as json_repair
from ebooklib import epub
from pyquery import PyQuery
from tqdm import tqdm
from pydantic import parse_obj_as

from .novel_anls_models import (
    BookAnalysisReport, BookMeta, Chapter, ChapterSummary,
    TrainingDatasetMeta,
    MODULE_CLASS_MAP,
)
from .util import read_text, write_text, json_dump_model

logging.basicConfig(
    level=logging.INFO, 
    format='[%(asctime)s][%(name)s][%(levelname)s] %(message)s'
)
logger = logging.getLogger(__name__)

from .novel_anls_agent import NovelAnlsAgent



def _local_name(el) -> str:
    """取元素的本地标签名（剥离 XHTML 默认命名空间前缀）。"""
    return el.tag.split('}')[-1]

def _remove_elements_by_local_tag(doc, tags) -> None:
    """按本地标签名移除元素（CSS 选择器在 XHTML 命名空间下会失配）。"""
    targets = [
        el[0]
        for el in doc('*').items()
        if _local_name(el[0]) in tags
    ]
    for el in targets:
        parent = el.getparent()
        if parent is not None:
            parent.remove(el)

def _first_heading_text(doc) -> Optional[str]:
    """按本地标签名取文档顺序第一个 h1/h2/h3 的文本。"""
    for el in doc('*').items():
        if _local_name(el[0]) in ('h1', 'h2', 'h3'):
            return el.text().strip()
    return None


def extract_text_from_epub(epub_path: str) -> List[Chapter]:
    """解析 EPUB，按 spine 顺序提取章节。"""
    book = epub.read_epub(epub_path)
    chapters = []
    chapter_index = 1

    get_item = getattr(book, 'get_item_with_id', None) or book.get_item
    for item_id, _ in book.spine:
        item = get_item(item_id)
        if item is None or item.get_type() != 9:  # ITEM_DOCUMENT
            continue

        content = item.get_content()
        doc = PyQuery(content)
        _remove_elements_by_local_tag(doc, ('script', 'style'))

        text = doc.text()
        text = re.sub(r"\n\s*\n", "\n\n", text).strip()

        if not text:
            continue

        title = _first_heading_text(doc)
        if title is None:
            title = f"第{chapter_index}章"

        chapters.append(Chapter(
            index=chapter_index,
            title=title,
            text=text,
        ))
        chapter_index += 1

    return chapters


class BookAnalyzerOrchestrator:
    """负责 EPUB 解析、阶段调度、结果汇总和报告保存。"""

    def __init__(self, args):
        self.args = args
        self.epub_path = args.fname
        self.book_dir = path.dirname(self.epub_path)
        self.book_name = path.splitext(path.basename(self.epub_path))[0]
        self.cache_dir = path.join(self.book_dir, f"{self.book_name}_anls")
        self.book_meta = BookMeta(
            book_title=getattr(args, 'book_title', None),
            author=getattr(args, 'author', None),
            blurb=getattr(args, 'blurb', None),
        )
        self.max_workers_stage1 = getattr(args, 'threads', 8)
        self.max_workers_stage2 = getattr(args, 'threads', 10)
        self.agent = NovelAnlsAgent(args)

        self.chapters: List[Chapter] = []
        self.summaries: List[ChapterSummary] = []
        self.report: Dict[str, Any] = {}

    def _scan_single_chapter(self, chapter: Chapter) -> ChapterSummary:
        """单章扫描任务（供线程池调用）。优先使用缓存，缓存未命中时调用 LLM。"""
        cached = self._load_cached_summary(chapter.index)
        if cached is not None:
            logger.info(f"♻️ 章节 {chapter.index} 使用缓存摘要，跳过 LLM 扫描")
            return chapter.index, cached
        summary = self.agent.scan_chapter(
            chapter_index=chapter.index,
            chapter_title=chapter.title,
            chapter_text=chapter.text,
        )
        self._save_cached_summary(chapter.index, summary)
        return chapter.index, summary

    def _cache_file_path(self, chapter_index: int) -> str:
        """章节摘要缓存文件路径：{缓存目录}/ch_{章号:04d}.json。"""
        return path.join(self.cache_dir, f"ch_{chapter_index:04d}.json")

    def _load_cached_summary(self, chapter_index: int) -> Optional[ChapterSummary]:
        """从缓存目录读取章节摘要；缓存缺失或损坏时返回 None。"""
        cache_file = self._cache_file_path(chapter_index)
        if not path.isfile(cache_file):
            return None
        try:
            data = json.loads(read_text(cache_file))
            return parse_obj_as(ChapterSummary, data)
        except Exception as error:  # noqa: BLE001
            logger.warning(f"⚠️ 章节 {chapter_index} 缓存损坏，将重新扫描: {error}")
            return None

    def _save_cached_summary(self, chapter_index: int, summary: ChapterSummary) -> None:
        """将章节摘要写入缓存目录。"""
        os.makedirs(self.cache_dir, exist_ok=True)
        write_text(self._cache_file_path(chapter_index), json_dump_model(summary))

    def _run_stage1(self) -> None:
        """执行阶段一：并行扫描所有章节。"""
        max_chapters = getattr(self.args, 'max_chapters', None)
        target = self.chapters
        if max_chapters:
            target = target[:max_chapters]
            logger.info(f"⚠️ 仅处理前 {max_chapters} 章（限制模式）")

        logger.info(
            f"🔍 阶段一：并行扫描（共 {len(target)} 章，"
            f"并发数 {self.max_workers_stage1}）..."
        )

        futures = []
        with ThreadPoolExecutor(max_workers=self.max_workers_stage1) as executor:
            for chapter in target:
                future = executor.submit(self._scan_single_chapter, chapter)
                futures.append(future)

            results = {}
            with tqdm(total=len(futures), desc="扫描进度") as pbar:
                for future in as_completed(futures):
                    idx, summary = future.result()
                    results[idx] = summary
                    pbar.update(1)

        self.summaries = [results[index] for index in sorted(results.keys())]
        logger.info(f"✅ 阶段一完成，共 {len(self.summaries)} 份摘要")

    def _aggregate_single_module(self, module_name: str) -> tuple:
        """单模块聚合任务（供线程池调用）。"""
        if module_name not in MODULE_CLASS_MAP:
            return module_name, {"error": f"未找到模块 {module_name} 的模型"}

        try:
            result = self.agent.aggregate_module(
                module_name=module_name,
                summaries=self.summaries,
                book_meta=self.book_meta,
            )
            return module_name, result.model_dump()
        except Exception as error:
            return module_name, {"error": str(error), "module": module_name}

    def _run_stage2(self) -> None:
        """执行阶段二：并行聚合所有模块。"""
        if not self.summaries:
            logger.info("❌ 错误：没有章节摘要，请先执行阶段一")
            return

        module_names = list(MODULE_CLASS_MAP.keys())
        logger.info(
            f"🧩 阶段二：并行聚合（共 {len(module_names)} 个模块，"
            f"并发数 {self.max_workers_stage2}）..."
        )

        futures = []
        with ThreadPoolExecutor(max_workers=self.max_workers_stage2) as executor:
            for module_name in module_names:
                future = executor.submit(
                    self._aggregate_single_module,
                    module_name,
                )
                futures.append(future)

            with tqdm(total=len(futures), desc="聚合进度") as pbar:
                for future in as_completed(futures):
                    module_name, data = future.result()
                    self.report[module_name] = data
                    pbar.update(1)

        logger.info("✅ 阶段二完成，全部模块聚合完毕")

    def load_chapters(self) -> None:
        """加载并解析 EPUB。"""
        logger.info(f"📖 正在解析 EPUB: {self.epub_path}")
        self.chapters = extract_text_from_epub(self.epub_path)
        logger.info(f"✅ 共解析出 {len(self.chapters)} 章")

    def save_report(self, output_path: str = "book_analysis_report.json") -> None:
        """保存最终报告。"""
        training_meta = None
        if not self.args.no_training_meta:
            training_meta = self._build_training_dataset_meta()
        report = BookAnalysisReport(
            book_meta=self.book_meta,
            total_chapters=len(self.summaries),
            chapter_summaries=self.summaries,
            modules=self.report,
            training_dataset_meta=training_meta,
        )
        with open(output_path, "w", encoding="utf-8") as file:
            json.dump(report.model_dump(mode="json"), file, ensure_ascii=False, indent=2)
        logger.info(f"💾 完整报告已保存至: {output_path}")

    def _build_training_dataset_meta(self) -> TrainingDatasetMeta:
        """汇总章节级 training_sample 生成全书级训练数据集元信息。"""
        samples = [
            s.training_sample for s in self.summaries if s.training_sample is not None
        ]
        task_counts: Dict[str, int] = {}
        template_counts: Dict[str, int] = {}
        for s in samples:
            if s.instruction_type:
                task_counts[s.instruction_type] = task_counts.get(s.instruction_type, 0) + 1
            if s.prompt_template_id:
                template_counts[s.prompt_template_id] = template_counts.get(s.prompt_template_id, 0) + 1
        chunk_words = [s.chunk_word_count for s in samples if s.chunk_word_count]
        return TrainingDatasetMeta(
            dataset_name=self.book_meta.book_title,
            dataset_version="v1",
            total_samples=len(samples),
            sample_count_by_task=task_counts,
            chunk_count=len(samples),
            avg_chunk_word_count=sum(chunk_words) / len(chunk_words) if chunk_words else None,
            prompt_template_coverage=template_counts,
            source_book_count=1,
            license=getattr(self.args, 'license', None),
            data_origin_pipeline="BookerNovelTool/v1",
        )

    def run_full_pipeline(self, output_path: str) -> BookAnalysisReport:
        """全自动执行完整流程。"""
        self.load_chapters()
        self._run_stage1()
        self._run_stage2()
        self.save_report(output_path)
        training_meta = None
        if not self.args.no_training_meta:
            training_meta = self._build_training_dataset_meta()
        return BookAnalysisReport(
            book_meta=self.book_meta,
            total_chapters=len(self.summaries),
            chapter_summaries=self.summaries,
            modules=self.report,
            training_dataset_meta=training_meta,
        )

    def run(self) -> None:
        """打印分析结果摘要。"""
        if not self.epub_path.endswith('.epub'):
            logger.fatal('请提供 EPUB 文件')
            return
        output_path = path.join(self.book_dir, f"{self.book_name}.json")
        if path.isfile(output_path):
            logger.warn('EPUb 已处理')
            return
        result = self.run_full_pipeline(output_path)
        logger.info("\n🎉 拆解完成！")
        logger.info(f"已生成 {len(result.modules)} 个模块")
        for module_name in result.modules.keys():
            logger.info(f"  - {module_name}")


def novel_anls(args):
    """CLI 入口函数。"""
    orchestrator = BookAnalyzerOrchestrator(args)
    orchestrator.run()


def reg_subparser(subparsers):
    novel_anls_parser = subparsers.add_parser("anls", help="分析 EPUB 小说")
    novel_anls_parser.add_argument("fname", help="EPUB 文件名")
    novel_anls_parser.add_argument("-t", "--threads", type=int, default=8, help="线程数")
    novel_anls_parser.add_argument("-mc", "--max-chapters", type=int, default=None, help="处理章节数上限")
    novel_anls_parser.add_argument("--book-title", default=None, help="书名")
    novel_anls_parser.add_argument("--author", default=None, help="作者名")
    novel_anls_parser.add_argument("--blurb", default=None, help="书籍简介")
    novel_anls_parser.add_argument("-TM", "--no-training-meta", action="store_true",
        help="不汇总章节级 training_sample 生成 training_dataset_meta")
    novel_anls_parser.add_argument("--license", default=None, help="来源作品授权状态")
    novel_anls_parser.set_defaults(func=novel_anls)
