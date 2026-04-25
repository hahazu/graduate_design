"""知识库模块：加载与检索。"""

from .loader import load_all
from .retriever import KBRetriever

__all__ = ["load_all", "KBRetriever"]
