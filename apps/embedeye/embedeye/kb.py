"""嵌入式知识库：本地 Markdown，按标签命中 + 字面重叠打分检索，不依赖分词库和模型。

文件格式（kb/*.md）：

    # 分类
    ## 条目标题
    tags: 关键词1, 关键词2
    正文若干行
"""
import os
import re


class Section:
    def __init__(self, title, tags, body):
        self.title, self.tags, self.body = title, tags, body


def _bigrams(s):
    s = re.sub(r"\s+", "", s)
    return {s[i:i + 2] for i in range(len(s) - 1)}


class KnowledgeBase:
    def __init__(self, path=None):
        self.sections = []
        self.path = path
        if path:
            self.load(path)

    def load(self, path):
        self.sections = []
        for name in sorted(os.listdir(path)):
            if not name.endswith(".md") or name.startswith("SOURCES"):
                continue
            try:
                with open(os.path.join(path, name), encoding="utf-8") as f:
                    text = f.read()
            except OSError:
                continue
            for block in re.split(r"(?m)^##\s+", text)[1:]:
                lines = block.strip().split("\n")
                title = lines[0].strip()
                tags, body = [], []
                for line in lines[1:]:
                    m = re.match(r"tags:\s*(.*)", line)
                    if m:
                        tags = [t.strip().lower() for t in m.group(1).split(",") if t.strip()]
                    else:
                        body.append(line.rstrip())
                if title and body:
                    self.sections.append(Section(title, tags, "\n".join(body).strip()))
        self._index = [(s, _bigrams((s.title + s.body).lower())) for s in self.sections]
        self._tags = [(s, [t for t in s.tags]) for s in self.sections]
        return len(self.sections)

    def search(self, query, limit=2, budget=520):
        """返回最相关的几个条目，按“【知识库·标题】正文”格式。"""
        q = (query or "").lower()
        if not q or not self.sections:
            return []
        qg = _bigrams(re.sub(r"\s+", "", q))
        scored = []
        for sec, tags in self._tags:
            score = sum(6 for t in tags if t in q)
            if score:
                scored.append((score, sec))
        if qg:
            overlapable = [(sec, grams) for sec, grams in self._index]
            for sec, grams in overlapable:
                if not grams:
                    continue
                s = len(qg & grams)
                if s:
                    scored.append((s, sec))
        best = {}
        for score, sec in scored:
            best[sec.title] = max(best.get(sec.title, 0), score)
        ranked = sorted(best.items(), key=lambda kv: -kv[1])[:limit]
        out = []
        for title, _ in ranked:
            sec = next(s for s in self.sections if s.title == title)
            body = sec.body if len(sec.body) <= budget else sec.body[:budget].rstrip() + "…"
            out.append(f"【知识库·{sec.title}】\n{body}")
        return out
