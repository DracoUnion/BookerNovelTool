#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""pub-rr 子命令：Pydantic 数据模型。"""

from typing import List

from pydantic import BaseModel, Field


class Chapter(BaseModel):
    """单章：序号、标题、正文（已转为 HTML）。"""

    no: int = Field(..., description='章号')
    title: str = Field(..., description='章标题')
    body: str = Field(..., description='章正文（HTML）')


class PublishPlan(BaseModel):
    """发布计划：小说元信息与待发布章节列表。"""

    title: str = Field(..., description='小说标题')
    description: str = Field(..., description='小说简介（50~4000 字）')
    genres: List[str] = Field(..., description='流派（最多 4 个）')
    tags: List[str] = Field(..., description='标签')
    chapters: List[Chapter] = Field(..., description='待发布章节，按顺序排列')
