"""OSC 7501 record store with lifetimes and limits required by the spec."""

from .parser import KNOWN, STATES, Parser


class RecordStore:
    """The terminal's set of records, with the lifetimes and limits the spec requires."""

    def __init__(self, max_records=256):
        self.records = {}
        self.max_records = max_records
        self.seq = 0

    def _inherit_app(self, rid, rec):
        if "app" in rec:
            return rec
        parts = rid.split("/") if rid else []
        for i in range(len(parts) - 1, -1, -1):   # nearest ancestor first, then root
            anc = self.records.get("/".join(parts[:i]))
            if anc and "app" in anc:
                return dict(rec, app=anc["app"])
        return rec

    def apply(self, report: bytes) -> bool:
        """Apply one report. Returns True when the visible projection changed."""
        rec = Parser.parse_body(report)
        if not rec:
            return False
        state = rec.pop("state")
        rid = rec.pop("id", "")
        return self.apply_record(rid, state, rec)

    def apply_record(self, rid: str, state: str, fields: dict | None = None) -> bool:
        """Apply one already-decoded record (used by OSC 7501 and Rex events)."""
        if state not in STATES:
            return False
        rid = rid or ""
        if state == "clear":
            if rid == "":
                changed = bool(self.records)
                self.records.clear()
            else:
                dead = [k for k in self.records if k == rid or k.startswith(rid + "/")]
                changed = bool(dead)
                for k in dead:
                    del self.records[k]
            if changed:
                self.seq += 1
            return changed
        rec = {k: v for k, v in (fields or {}).items()
               if k in KNOWN and k not in ("state", "id") and v is not None}
        rec["state"] = state
        rec = self._inherit_app(rid, rec)
        old = self.records.get(rid)
        changed = old is None or any(
            old.get(f) != rec.get(f)
            for f in ("state", "kind", "msg", "title", "progress", "app")
        )
        if not changed:
            return False
        self.seq += 1
        rec["seq"] = self.seq
        self.records[rid] = rec
        if len(self.records) > self.max_records:
            oldest = min(self.records, key=lambda k: self.records[k]["seq"])
            del self.records[oldest]
        return True

    def remove_ids(self, ids) -> bool:
        """Remove exact record IDs (as reported by Rex program_status_removed)."""
        removed = False
        for rid in ids or ():
            key = "" if rid == "(root)" else (rid or "")
            if key in self.records:
                del self.records[key]
                removed = True
        if removed:
            self.seq += 1
        return removed

    def clear(self):
        """Drop everything (session killed). Returns True when something went."""
        changed = bool(self.records)
        self.records.clear()
        if changed:
            self.seq += 1
        return changed

    def drop_transient(self):
        """Process exit / new shell prompt: drop working+blocked+idle, keep done+error."""
        dead = [k for k, v in self.records.items() if v["state"] in ("working", "blocked", "idle")]
        for k in dead:
            del self.records[k]
        if dead:
            self.seq += 1
        return bool(dead)

    def clear_finished(self):
        """Acknowledge finished work: drop done+error, keep live records."""
        dead = [k for k, v in self.records.items() if v["state"] in ("done", "error")]
        for k in dead:
            del self.records[k]
        if dead:
            self.seq += 1
        return bool(dead)

    def snapshot(self):
        return [dict(id=k or "(root)", **v) for k, v in sorted(self.records.items())]

    def worst(self):
        """Record that should drive presentation: error > blocked > done > working > idle."""
        order = {"error": 0, "blocked": 1, "done": 2, "working": 3, "idle": 4}
        if not self.records:
            return None
        rid, rec = min(self.records.items(),
                       key=lambda item: (order.get(item[1]["state"], 9), item[1]["seq"]))
        return {"id": rid or "(root)", **rec}
