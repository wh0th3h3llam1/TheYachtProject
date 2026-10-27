"""Provenance graph on two append-only tables.

Node types: sensor, statement, sample, event, alert, explanation, action, decision, passage,
plus two small extensions the report's list implies but does not name: ``approval`` (who
approved or rejected an action, and when) and ``evidence`` (a media file and its SHA-256).

Edge types (source -> destination):

* ``derived_from``  the source was produced from the destination
                    (statement -> sensor, event -> statement, alert -> event, explanation -> alert)
* ``supports``      the source is independent corroboration of the destination (sample -> event)
* ``refers_to``     the source cites the destination (explanation -> passage, action -> alert,
                    approval -> action, decision -> statement)
* ``proposes``      the source asked for the destination (alert | explanation -> action)
* ``decides``       the source ruled on the destination (decision -> action)

Nothing here updates or deletes. Paths are walked with recursive SQL, so the same queries
run on SQLite and PostgreSQL, and the model maps one-to-one onto a property graph.
"""
from __future__ import annotations

from typing import Any, Iterable

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from ..db import Database
from ..db.models import Edge, Node

NODE_TYPES = ("sensor", "statement", "sample", "event", "alert", "explanation", "action", "decision",
              "passage", "approval", "evidence")
EDGE_TYPES = ("derived_from", "supports", "refers_to", "proposes", "decides")


def _node(n: Node) -> dict[str, Any]:
    return {"id": n.id, "type": n.type, "ts": n.ts, "payload": n.payload}


class GraphStore:
    def __init__(self, db: Database, clock=None) -> None:
        self.db = db
        self.clock = clock

    def _now(self) -> float:
        import time

        return self.clock.now() if self.clock else time.time()

    # ---- writes (append only) -------------------------------------------------
    def add(self, nodes: Iterable[dict[str, Any]] = (), edges: Iterable[tuple[str, str, str]] = (),
            ts: float | None = None) -> tuple[int, int]:
        """Insert nodes and edges in one transaction. Existing ids are left untouched.

        ``nodes`` are dicts with id, type, ts and payload; ``edges`` are (src, type, dst).
        Returns how many nodes and edges were new.
        """
        nodes, edges = list(nodes), list(edges)
        for n in nodes:
            if n["type"] not in NODE_TYPES:
                raise ValueError(f"unknown node type {n['type']}")
        for _, etype, _ in edges:
            if etype not in EDGE_TYPES:
                raise ValueError(f"unknown edge type {etype}")
        now = self._now()
        n_new = e_new = 0
        with self.db.write() as s:
            if nodes:
                have = set(s.scalars(select(Node.id).where(Node.id.in_([n["id"] for n in nodes]))))
                seen: set[str] = set()
                for n in nodes:
                    if n["id"] in have or n["id"] in seen:
                        continue
                    seen.add(n["id"])
                    s.add(Node(id=n["id"], type=n["type"], ts=float(n.get("ts", now)),
                               payload=n.get("payload", {}), created_at=now))
                    n_new += 1
            if edges:
                srcs = list({e[0] for e in edges})
                existing = {(e.src, e.type, e.dst) for e in s.scalars(select(Edge).where(Edge.src.in_(srcs)))}
                for e in dict.fromkeys(edges):
                    if e in existing:
                        continue
                    s.add(Edge(src=e[0], type=e[1], dst=e[2], ts=ts if ts is not None else now))
                    e_new += 1
            try:
                s.flush()
            except IntegrityError:
                # Another writer inserted the same record first; append-only means that is fine.
                s.rollback()
                return self._add_one_by_one(nodes, edges, now, ts)
        return n_new, e_new

    def _add_one_by_one(self, nodes, edges, now, ts) -> tuple[int, int]:
        n_new = e_new = 0
        for n in nodes:
            try:
                with self.db.write() as s:
                    if s.get(Node, n["id"]) is None:
                        s.add(Node(id=n["id"], type=n["type"], ts=float(n.get("ts", now)),
                                   payload=n.get("payload", {}), created_at=now))
                        n_new += 1
            except Exception:
                pass
        for e in edges:
            try:
                with self.db.write() as s:
                    s.add(Edge(src=e[0], type=e[1], dst=e[2], ts=ts if ts is not None else now))
                    e_new += 1
            except Exception:
                pass
        return n_new, e_new

    # ---- reads -----------------------------------------------------------------
    def node(self, node_id: str) -> dict[str, Any] | None:
        with self.db.read() as s:
            n = s.get(Node, node_id)
            return _node(n) if n else None

    def nodes(self, ids: Iterable[str]) -> list[dict[str, Any]]:
        ids = list(dict.fromkeys(ids))
        if not ids:
            return []
        with self.db.read() as s:
            found = {n.id: _node(n) for n in s.scalars(select(Node).where(Node.id.in_(ids)))}
        return [found[i] for i in ids if i in found]

    def out(self, node_id: str, edge_type: str | None = None, node_type: str | None = None,
            since: float | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        """Nodes this node points at (oldest first; with ``limit`` the newest ones are kept)."""
        return self._neighbours(node_id, edge_type, node_type, True, since, limit)

    def into(self, node_id: str, edge_type: str | None = None, node_type: str | None = None,
             since: float | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        """Nodes that point at this node."""
        return self._neighbours(node_id, edge_type, node_type, False, since, limit)

    def _neighbours(self, node_id, edge_type, node_type, outgoing: bool, since, limit) -> list[dict[str, Any]]:
        with self.db.read() as s:
            q = select(Node).join(Edge, (Edge.dst if outgoing else Edge.src) == Node.id)
            q = q.where((Edge.src if outgoing else Edge.dst) == node_id)
            if edge_type:
                q = q.where(Edge.type == edge_type)
            if node_type:
                q = q.where(Node.type == node_type)
            if since is not None:
                q = q.where(Node.ts >= since)
            if limit:
                return [_node(n) for n in s.scalars(q.order_by(Node.ts.desc()).limit(limit))][::-1]
            return [_node(n) for n in s.scalars(q.order_by(Node.ts))]

    def edges_of(self, node_ids: Iterable[str]) -> list[dict[str, Any]]:
        ids = list(dict.fromkeys(node_ids))
        if not ids:
            return []
        with self.db.read() as s:
            rows = s.scalars(select(Edge).where(Edge.src.in_(ids) | Edge.dst.in_(ids)))
            return [{"src": e.src, "type": e.type, "dst": e.dst, "ts": e.ts} for e in rows]

    def walk(self, start: str, max_depth: int = 4, edge_types: Iterable[str] | None = None,
             direction: str = "both", limit: int = 2000) -> dict[str, int]:
        """Ids reachable from ``start`` with their distance, by recursive SQL."""
        types = [t for t in (edge_types or EDGE_TYPES) if t in EDGE_TYPES]
        type_list = ",".join(f"'{t}'" for t in types)
        if direction == "out":
            step, cond = "e.dst", "e.src = w.id"
        elif direction == "in":
            step, cond = "e.src", "e.dst = w.id"
        else:
            step, cond = "CASE WHEN e.src = w.id THEN e.dst ELSE e.src END", "(e.src = w.id OR e.dst = w.id)"
        sql = text(
            "WITH RECURSIVE w(id, depth) AS ("
            " SELECT :start, 0 UNION "
            f" SELECT {step}, w.depth + 1 FROM graph_edge e JOIN w ON {cond} "
            f" WHERE w.depth < :max_depth AND e.type IN ({type_list})) "
            "SELECT id, MIN(depth) AS depth FROM w GROUP BY id ORDER BY depth LIMIT :limit")
        with self.db.read() as s:
            return {row[0]: int(row[1]) for row in s.execute(sql, {"start": start, "max_depth": max_depth, "limit": limit})}

    def subgraph(self, start: str, max_depth: int = 3, limit: int = 400) -> dict[str, Any]:
        """Everything within ``max_depth`` hops of a node, for the console and the export bundle."""
        reach = self.walk(start, max_depth=max_depth, limit=limit)
        nodes = self.nodes(reach.keys())
        ids = {n["id"] for n in nodes}
        edges = [e for e in self.edges_of(ids) if e["src"] in ids and e["dst"] in ids]
        for n in nodes:
            n["depth"] = reach.get(n["id"], 0)
        return {"root": start, "nodes": nodes, "edges": edges}

    def by_type(self, node_type: str, limit: int = 100, since: float | None = None) -> list[dict[str, Any]]:
        with self.db.read() as s:
            q = select(Node).where(Node.type == node_type)
            if since is not None:
                q = q.where(Node.ts >= since)
            return [_node(n) for n in s.scalars(q.order_by(Node.ts.desc()).limit(limit))]

    def counts(self) -> dict[str, int]:
        with self.db.read() as s:
            rows = s.execute(text("SELECT type, COUNT(*) FROM graph_node GROUP BY type")).all()
            edges = s.execute(text("SELECT COUNT(*) FROM graph_edge")).scalar_one()
        out = {r[0]: int(r[1]) for r in rows}
        out["_edges"] = int(edges)
        return out
