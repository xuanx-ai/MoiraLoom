"""Build role-local generations from a pinned World. Never rank secret documents."""

import re
import sqlite3
from collections import Counter, OrderedDict
from dataclasses import replace
from secrets import token_urlsafe

from ..world import WorldRef
from .model import RELATIONS, Page, check, read, records, tick, valid


def tokens(s):
    parts = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*|[\u3400-\u9fff]+", s.lower())
    for p in parts:
        if p.isascii():
            yield p.replace("-", "_")
        else:
            yield from p
            yield from (p[i : i + 2] for i in range(len(p) - 1))


def features(s):
    return Counter(tokens(s))


def distance(a, b):
    return sum((a.get(k, 0) - b.get(k, 0)) ** 2 for k in a.keys() | b.keys())


def rights(root, role):
    grants = dict(records(root, "grant"))
    active = {}
    for key, g in grants.items():
        if g["holder"] not in ("*", role):
            continue
        parent = key
        seen = set()
        while parent:
            check(parent not in seen)
            seen.add(parent)
            p = grants[parent]
            if p["revoked"] or (p["expires"] and tick(root) >= p["expires"]):
                break
            parent = p["parent"]
        else:
            active.setdefault(g["item"], []).append(key)
    return active


def adjacent(root, i, allowed, role, reverse=True):
    for side in ("out", "in") if reverse else ("out",):
        for kind in RELATIONS:
            for rid in sorted(root.members(side, i, kind)):
                e = root.relation(rid)
                other = e.target if side == "out" else e.source
                if other in allowed and {"*", role}.intersection(e.data["audience"]):
                    yield kind, other


def walk(root, start, allowed, role, depth):
    check(start in allowed)
    seen = {start}
    frontier = [start]
    for _ in range(depth):
        nxt = []
        for i in frontier:
            for _, j in adjacent(root, i, allowed, role):
                if j not in seen:
                    check(len(seen) < 200, "BUDGET")
                    seen.add(j)
                    nxt.append(j)
        frontier = nxt
    return seen - {start}


def lexical(docs, query):
    terms = set(tokens(query))
    if any(len(t) > 1 for t in terms):
        terms = {t for t in terms if t.isascii() or len(t) > 1}
    if not terms:
        return []
    db = sqlite3.connect(":memory:")
    try:
        db.execute("create virtual table ft using fts5(id unindexed, body)")
        db.executemany(
            "insert into ft values (?,?)",
            ((i, " ".join(tokens(s))) for i, s in docs.items()),
        )
        match = " OR ".join('"' + t + '"' for t in sorted(terms))
        return [
            i
            for (i,) in db.execute(
                "select id from ft where ft match ? order by bm25(ft),id", (match,)
            )
        ]
    finally:
        db.close()


def rank(docs, query, mode, embed):
    if not query:
        return sorted(docs)
    ranks = []
    if mode in ("lexical", "hybrid"):
        ranks.append(lexical(docs, query))
    if mode in ("vector", "hybrid"):
        v = embed(query)
        ranks.append(sorted(docs, key=lambda i: (distance(v, embed(docs[i])), i)))
    scores = Counter()
    for ids in ranks:
        for n, key in enumerate(ids, 1):
            scores[key] += 1 / (60 + n)
    return sorted(scores, key=lambda i: (-scores[i], i))


class Retrieval:
    def __init__(self, embed=features, version="grams.v1"):
        self.embed = embed
        self.version = version
        self.tokens = OrderedDict()

    def bind(self, root, ctx):
        scope = ctx.binding.scope
        check(
            root.version.ref == WorldRef(scope.world_id, scope.branch_id)
            and ctx.base_revision == root.version.revision
        )
        return (root, ctx.binding, ctx.policy_revision, self.version)

    def issue(self, key, value):
        token = token_urlsafe()
        self.tokens[token] = (key, value)
        while len(self.tokens) > 2048:
            self.tokens.popitem(last=False)
        return token

    def resolve_token(self, token, key):
        entry = self.tokens.get(token)
        check(entry and entry[0] == key)
        return entry[1]

    def present(self, root, key, i):
        d = read(root, i, "item")
        return {
            "handle": self.issue(("hit", key), i),
            "subject": d["subject"],
            "predicate": d["predicate"],
            "value": d["value"],
            "kind": d["kind"],
            "text": d["text"],
            "source": read(root, d["source"], "source")["label"],
            "start": d["start"],
            "end": d["end"],
            "recorded": d["recorded"],
        }

    def ranked(self, docs, query, mode):
        try:
            return rank(docs, query, mode, self.embed)
        except sqlite3.Error as exc:
            from ..world import WorldError

            raise WorldError("INDEX_RETRY") from exc

    def search(self, root, ctx, spec):
        key = self.bind(root, ctx)
        check(
            1 <= spec.limit <= 10
            and 0 <= spec.depth <= 3
            and len(spec.query) <= 512
            and spec.mode in ("lexical", "hybrid", "vector")
        )
        role = ctx.binding.scope.role_id
        at = tick(root) if spec.valid_at is None else spec.valid_at
        check(at <= tick(root))
        acceptable = {i: read(root, i, "item") for i in rights(root, role)}
        eligible = {i for i, d in acceptable.items() if valid(d, at)}
        if spec.origin:
            start = self.resolve_token(spec.origin, ("hit", key))
            eligible = walk(root, start, eligible, role, spec.depth)
        docs = {
            i: acceptable[i]["text"]
            for i in eligible
            if all(
                not value or acceptable[i][k] == value
                for k, value in (
                    ("subject", spec.subject),
                    ("predicate", spec.predicate),
                    ("kind", spec.kind),
                    ("source", spec.source),
                )
            )
        }
        page_key = ("page", key, replace(spec, cursor=""))
        start = self.resolve_token(spec.cursor, page_key) if spec.cursor else 0
        ids = self.ranked(docs, spec.query, spec.mode)
        stop = start + spec.limit
        return Page(
            tuple(self.present(root, key, i) for i in ids[start:stop]),
            self.issue(page_key, stop) if stop < len(ids) else "",
        )

    def explain(self, root, ctx, handle):
        key = self.bind(root, ctx)
        role = ctx.binding.scope.role_id
        allowed = rights(root, role)
        i = self.resolve_token(handle, ("hit", key))
        check(i in allowed)
        return tuple(
            (kind, self.present(root, key, j))
            for kind, j in adjacent(root, i, allowed, role)
        )
