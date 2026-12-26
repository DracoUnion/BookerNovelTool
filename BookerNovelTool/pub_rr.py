#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""pub-rr 子命令：把本地小说目录发布到 Royal Road。

遵循 AGENTS.md 子命令约定：编排器 {PubRrOrchestrator} 保存于本文件，
入口函数 `pub_rr` 实例化编排器并调用 `run()`；`reg_subparser` 注册子命令。

本子命令不调用大模型，仅按逆向的网站接口进行 HTTP 发布：
  1. 读取小说目录（README.md 元信息 + 各章正文）
  2. 创建小说（含第一章/序章）：POST /author-dashboard/submissions/create
  3. 逐章发布剩余章节：GET /author-dashboard/chapters/new/{fictionId}
     取表单与防伪令牌，再 POST
每一步都写文件缓存（.pub_rr_state.yaml），支持断点续传。
"""

import logging
import os
import re
import time
from os import path
from typing import List, Optional
from urllib.parse import urljoin

import browser_cookie3
import markdown
import requests

from .util import read_text, read_yaml_model, write_yaml_model
from .pub_rr_models import Chapter, PublishPlan

logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s][%(name)s][%(levelname)s] %(message)s'
)
logger = logging.getLogger(__name__)

BASE_URL = 'https://www.royalroad.com'

# 默认示例小说目录（即任务中给出的九玄天尊目录）
NOVEL_DIR_DEFAULT = r'C:\Users\Administrator\Downloads\九玄天尊---灵小玄---725chs'

CHAPTER_FILE = re.compile(r'^(.+?)_(\d+)\.md$')
FICTION_ID_RE = re.compile(r'/fictions/(\d+)')
SUBMISSION_EDIT_RE = re.compile(r'/author-dashboard/submissions/edit/(\d+)')
STATE_FNAME = '.pub_rr_state.yaml'
CHAPTER_EDITOR_FORM_RE = re.compile(r'<form[^>]*id="chapterEditor"[^>]*>', re.I)
VALUE_RE = re.compile(r'\bvalue="([^"]*)"', re.I)
CHECKED_RE = re.compile(r'\bchecked\b', re.I)


class RoyalRoadClient:
    """Royal Road 作者后台 HTTP 客户端，复用 Firefox 中已登录的会话。"""

    def __init__(self, args):
        self.args = args
        self.sess = requests.Session()
        self.sess.cookies.update(browser_cookie3.firefox())
        self.sess.headers.update({
            'User-Agent': getattr(
                args, 'user_agent',
                'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0',
            ),
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        })
        self.conn_timeout = getattr(args, 'conn_timeout', 60)
        self.read_timeout = getattr(args, 'read_timeout', 120)
        self.delay = getattr(args, 'delay', 1.0)

    def _timeout(self):
        return (self.conn_timeout, self.read_timeout)

    def get(self, url: str) -> str:
        r = self.sess.get(BASE_URL + url, timeout=self._timeout())
        r.raise_for_status()
        return r.text

    def post(self, url: str, data) -> requests.Response:
        r = self.sess.post(BASE_URL + url, data=data, timeout=self._timeout())
        r.raise_for_status()
        return r

    @staticmethod
    def csrf_token(html: str) -> str:
        """从服务端渲染的表单页提取 __RequestVerificationToken 防伪令牌。"""
        m = re.search(
            r'name="__RequestVerificationToken"\s+type="hidden"\s+value="([^"]*)"',
            html,
        )
        if not m:
            raise RuntimeError('页面中未找到 __RequestVerificationToken 防伪令牌')
        return m.group(1)


def _md_to_html(text: str) -> str:
    """把章节 Markdown 正文转为 Royal Road 能正确渲染的 HTML。"""
    return markdown.markdown(text or '', extensions=['extra', 'sane_lists'])


def _form_defaults(html: str) -> dict:
    """提取表单中各控件的 name->默认值（保留 ConcurrencyToken 等隐藏字段）。"""
    defaults = {}
    for m in re.finditer(r'<(input|select|textarea)\b([^>]*)>', html, re.I):
        tag, attrs = m.group(1).lower(), m.group(2)
        nm = re.search(r'\bname="([^"]+)"', attrs)
        if not nm:
            continue
        name = nm.group(1)
        defaults.setdefault(name, '')
        if tag != 'input':
            continue
        itype = re.search(r'\btype="([^"]*)"', attrs)
        itype = itype.group(1).lower() if itype else 'text'
        if itype in ('checkbox', 'radio'):
            if CHECKED_RE.search(attrs):
                vm = VALUE_RE.search(attrs)
                defaults[name] = vm.group(1) if vm else 'on'
        else:
            vm = VALUE_RE.search(attrs)
            defaults[name] = vm.group(1) if vm else ''
    return defaults


class PubRrOrchestrator:
    """编排器：硬编码“创建小说 → 逐章发布”的固定流程。"""

    def __init__(self, args):
        self.args = args
        self.novel_dir = path.abspath(args.directory)
        self.state_fname = path.join(self.novel_dir, STATE_FNAME)
        self.client = RoyalRoadClient(args)
        self.plan: Optional[PublishPlan] = None

    # ── 文件缓存 ──────────────────────────────────────────

    def _load_state(self) -> dict:
        data = read_yaml_model(self.state_fname, None) or {}
        if not isinstance(data, dict):
            data = {}
        data.setdefault('fiction_id', None)
        data.setdefault('published', [])
        return data

    def _save_state(self, state: dict) -> None:
        write_yaml_model(self.state_fname, state)

    # ── 步骤 1：加载小说目录 ─────────────────────────────

    def step_load_novel(self) -> PublishPlan:
        readme = read_text(path.join(self.novel_dir, 'README.md')) or ''
        lines = [l for l in readme.splitlines() if l.strip()]
        title = lines[0].lstrip('# ').strip() if lines else path.basename(self.novel_dir)
        description = '\n'.join(lines[1:]).strip() or title
        description = description[:4000]
        if len(description) < 50:
            description = (description + ' ') * (50 // len(description) + 1)
            description = description[:50]

        chapters = self._discover_chapters()
        if not chapters:
            raise RuntimeError(f'目录 {self.novel_dir} 中未发现章节文件 (*_NNN.md)')

        plan = PublishPlan(
            title=title[:120],
            description=description,
            genres=list(self.args.genre),
            tags=list(self.args.tag),
            chapters=chapters,
        )
        self.plan = plan
        logger.info(
            '已加载小说：%s（%d 章，流派 %s，标签 %s）',
            plan.title, len(plan.chapters), plan.genres, plan.tags,
        )
        return plan

    def _discover_chapters(self) -> List[Chapter]:
        """优先按 SUMMARY.md 中的链接顺序，否则按文件名数字后缀排序。"""
        summary_fname = path.join(self.novel_dir, 'SUMMARY.md')
        order: List[str] = []
        if path.isfile(summary_fname):
            summary = read_text(summary_fname) or ''
            order = re.findall(r'\]\(([^)]*_(\d+)\.md)\)', summary)
            order = [fname for fname, _ in order]

        files = []
        for fname in os.listdir(self.novel_dir):
            m = CHAPTER_FILE.match(fname)
            if m:
                files.append((int(m.group(2)), fname))
        files.sort()
        by_name = {fname: num for num, fname in files}

        chapters: List[Chapter] = []
        seen = set()
        for fname in order:
            if fname in by_name and fname not in seen:
                ch = self._parse_chapter(path.join(self.novel_dir, fname))
                if ch.title.lower().startswith('chapter'):
                    chapters.append(ch)
                    seen.add(fname)
        for _, fname in files:
            if fname not in seen:
                ch = self._parse_chapter(path.join(self.novel_dir, fname))
                if ch.title.lower().startswith('chapter'):
                    chapters.append(ch)
        return chapters

    @staticmethod
    def _parse_chapter(fname: str) -> Chapter:
        text = read_text(fname) or ''
        parts = text.split('\n', 1)
        title = parts[0].lstrip('# ').strip() if parts else path.basename(fname)
        body = parts[1].strip() if len(parts) > 1 else ''
        base = path.basename(fname)
        m = re.search(r'_(\d+)\.md$', base)
        no = int(m.group(1)) if m else 0
        return Chapter(no=no, title=title, body=_md_to_html(body))

    # ── 步骤 2：创建小说（含第一章/序章）──────────────────

    def step_create_fiction(self) -> int:
        state = self._load_state()
        if state.get('fiction_id'):
            logger.info('小说已创建，id=%s，跳过创建步骤', state['fiction_id'])
            return int(state['fiction_id'])
        if getattr(self.args, 'fiction_id', None):
            logger.info('使用指定小说 id=%s，跳过创建步骤', self.args.fiction_id)
            state['fiction_id'] = int(self.args.fiction_id)
            self._save_state(state)
            return int(self.args.fiction_id)

        plan = self.plan
        logger.info('获取创建小说表单：/author-dashboard/submissions/create')
        html = self.client.get('/author-dashboard/submissions/create')
        token = self.client.csrf_token(html)

        fields = [
            ('title', plan.title),
            ('description', plan.description),
            ('PrologueTitle', plan.chapters[0].title),
            ('PrologueContent', plan.chapters[0].body),
            ('ManagedRelease', 'false'),
            ('__RequestVerificationToken', token),
        ]
        for genre in plan.genres:
            fields.append(('genres', genre))
        for tag in plan.tags:
            fields.append(('tags', tag))

        logger.info('创建小说（含第一章 "%s"）：%s', plan.chapters[0].title, plan.title)
        if self.args.dry_run:
            logger.info('[dry-run] 跳过实际提交')
            fiction_id = 0
        else:
            r = self.client.post('/author-dashboard/submissions/create', data=fields)
            fiction_id = self._extract_fiction_id(r)
            logger.info('小说创建成功，id=%s', fiction_id)

        state['fiction_id'] = fiction_id
        self._save_state(state)
        return fiction_id

    @staticmethod
    def _extract_fiction_id(response: requests.Response) -> int:
        urls = [response.url] + [h.headers.get('Location', '') for h in response.history]
        for u in urls:
            m = FICTION_ID_RE.search(u)
            if m:
                return int(m.group(1))
        # 创建成功后会回落到 submissions 列表页，新小说的编辑链接形如
        # /author-dashboard/submissions/edit/252723
        for pattern in (FICTION_ID_RE, SUBMISSION_EDIT_RE):
            m = pattern.search(response.text)
            if m:
                return int(m.group(1))
        raise RuntimeError(f'无法从响应中解析小说 id：url={response.url}')

    # ── 步骤 3：逐章发布剩余章节 ──────────────────────────

    def step_publish_chapters(self, fiction_id: int) -> None:
        state = self._load_state()
        published = set(int(x) for x in state.get('published', []))
        pending = [ch for ch in self.plan.chapters[1:] if ch.no not in published]
        if not pending:
            logger.info('所有章节均已发布，无需继续')
            return
        logger.info('开始发布剩余 %d 章（间隔 %.1f 秒）', len(pending), self.client.delay)
        for idx, ch in enumerate(pending, 1):
            self._publish_one(fiction_id, ch)
            published.add(ch.no)
            state['published'] = sorted(published)
            self._save_state(state)
            logger.info('进度：%d/%d', idx, len(pending))
            if idx < len(pending):
                time.sleep(self.client.delay)
        logger.info('全部章节发布完毕')

    def _publish_one(self, fiction_id: int, ch: Chapter) -> None:
        url = f'/author-dashboard/chapters/new/{fiction_id}'
        logger.info('获取第 %d 章发布表单：%s', ch.no, url)
        try:
            html = self.client.get(url)
        except requests.HTTPError as ex:
            if getattr(ex.response, 'status_code', None) == 404:
                raise RuntimeError(
                    f'第 {ch.no} 章发布页 404：小说 {fiction_id} 可能仍处于审核中（Pending）。'
                    ' 请在 Royal Road 作者后台确认小说已获批，再运行 pub-rr 发布剩余章节'
                ) from ex
            raise
        token = self.client.csrf_token(html)

        form_m = CHAPTER_EDITOR_FORM_RE.search(html)
        action = None
        if form_m:
            am = re.search(r'\baction="([^"]*)"', form_m.group(0))
            if am:
                action = am.group(1)
        post_url = urljoin(BASE_URL + url, action) if action else BASE_URL + url

        fields = _form_defaults(html)
        for name in fields:
            low = name.lower()
            if low == 'title':
                fields[name] = ch.title
            elif 'content' in low or low in ('body', 'synopsis'):
                fields[name] = ch.body
        fields['__RequestVerificationToken'] = token
        fields['Status'] = 'Published'
        fields['fid'] = str(fiction_id)

        logger.info('发布第 %d 章：%s -> %s', ch.no, ch.title, post_url)
        if self.args.dry_run:
            logger.info('[dry-run] 跳过实际提交')
            return
        r = self.client.post(post_url, data=list(fields.items()))
        # 成功后通常回到章节列表/编辑页并出现成功提示；失败则回到表单并带验证错误
        if 'chapterEditor' in r.text and 'validation-summary-errors' in r.text:
            raise RuntimeError(f'第 {ch.no} 章发布被服务端拒绝（验证错误），url={r.url}')
        logger.info('第 %d 章提交完成（%s）', ch.no, r.url)


# ── 主流程 ──────────────────────────────────────────────

def pub_rr(args):
    """入口函数：创建编排器并运行。"""
    if getattr(args, 'debug', False):
        logger.setLevel(logging.DEBUG)
    orchestrator = PubRrOrchestrator(args)
    plan = orchestrator.step_load_novel()
    print('=' * 60)
    print('拟发布到 Royal Road：')
    print(f'  标题：{plan.title}')
    print(f'  流派：{", ".join(plan.genres)}  标签：{", ".join(plan.tags)}')
    print(f'  章节：{len(plan.chapters)} 章（第 {plan.chapters[0].no} 章作为序章/第一章）')
    print('  目录：', orchestrator.novel_dir)
    print('=' * 60)
    if args.dry_run:
        print('[dry-run] 仅校验，未提交任何内容')
        return
    if not getattr(args, 'yes', False):
        confirm = input('确定向 Royal Road 提交上述小说？(yes/no): ').strip().lower()
        if confirm != 'yes':
            logger.info('已取消')
            return
    fiction_id = orchestrator.step_create_fiction()
    orchestrator.step_publish_chapters(fiction_id)
    logger.info('pub-rr 完成')


def reg_subparser(subparsers):
    parser = subparsers.add_parser(
        "pub-rr", help="把本地小说目录发布到 Royal Road",
    )
    parser.add_argument(
        "directory", nargs='?', default=NOVEL_DIR_DEFAULT,
        help=f"小说目录（默认 {NOVEL_DIR_DEFAULT}）",
    )
    parser.add_argument("-g", "--genre", action="append", default=["fantasy"],
                        help="小说流派（最多 4 个，可多次指定，默认 fantasy）")
    parser.add_argument("-t", "--tag", action="append", default=["cultivation"],
                        help="小说标签（可多次指定，默认 cultivation）")
    parser.add_argument("--fiction-id", type=int, default=None,
                        help="已存在小说的 id（跳过创建步骤，直接发布章节）")
    parser.add_argument("--delay", type=float, default=1.0,
                        help="逐章发布之间的间隔秒数（默认 1.0）")
    parser.add_argument("--dry-run", action="store_true",
                        help="只解析与校验，不实际提交到网站")
    parser.add_argument("-y", "--yes", action="store_true",
                        help="跳过确认提示，直接提交")
    parser.add_argument("-ST", "--no-stream", action="store_true",
                        help="关闭流式输出模式（全局参数占位）")
    parser.add_argument("-TN", "--no-think", action="store_true",
                        help="关闭思考模式（全局参数占位）")
    parser.set_defaults(func=pub_rr)
