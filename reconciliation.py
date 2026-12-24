"""Deterministic reconciliation of an existing purchase order."""

import json
from datetime import date
from decimal import Decimal
from uuid import uuid4


class Reconciliation:
    def __init__(self, store):
        self.store = store
        with store.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS reconciliation_sources (
                    tenant TEXT, order_number TEXT, evidence TEXT NOT NULL,
                    PRIMARY KEY (tenant, order_number));
                CREATE TABLE IF NOT EXISTS reconciliations (
                    id TEXT PRIMARY KEY, tenant TEXT NOT NULL, order_number TEXT NOT NULL,
                    owner TEXT NOT NULL, status TEXT NOT NULL, evidence TEXT NOT NULL,
                    result TEXT NOT NULL, decision TEXT);
            """)
            demo = {
                "order": {"version": "v1", "factory": "A 工厂", "supplier": "S-017",
                          "sku": "M-208", "quantity": 100, "price": "52.00", "basis": "CNY/件/含税"},
                "quote": {"id": "Q-1042-v1", "factory": "A 工厂", "supplier": "S-017",
                          "sku": "M-208", "quantity": 100, "price": "50.00",
                          "basis": "CNY/件/含税", "expires": "2099-12-31"},
                "sop": {"version": "A-采购-v3", "factory": "A 工厂",
                        "effective": "2026-01-01", "threshold": "0.02"},
            }
            db.execute("INSERT OR IGNORE INTO reconciliation_sources VALUES (?, ?, ?)",
                       ("atlas", "PO-1042", json.dumps(demo, ensure_ascii=False)))

    @staticmethod
    def evaluate(evidence, today):
        order, quote, sop = (evidence.get(key) or {} for key in ("order", "quote", "sop"))
        fields = ("factory", "supplier", "sku", "quantity", "basis")
        if (not all(order.get(key) and order[key] == quote.get(key) for key in fields)
                or not order.get("version") or not quote.get("id") or not sop.get("version")
                or sop.get("factory") != order.get("factory")):
            return "needs_information", {"reason": "缺少证据或订单、报价与 SOP 口径不一致"}
        try:
            if date.fromisoformat(quote["expires"]) < today or date.fromisoformat(sop["effective"]) > today:
                return "needs_information", {"reason": "报价已过期或 SOP 尚未生效"}
            quoted = Decimal(quote["price"])
            ordered = Decimal(order["price"])
            threshold = Decimal(sop["threshold"])
            if not all(value.is_finite() for value in (quoted, ordered, threshold)):
                raise ValueError
            if quoted <= 0 or ordered < 0 or threshold < 0 or order["quantity"] <= 0:
                raise ValueError
        except (KeyError, TypeError, ValueError, ArithmeticError):
            return "needs_information", {"reason": "金额、数量或有效期无法核实"}
        delta = ordered - quoted
        deviation = abs(delta) / quoted
        status = "awaiting_approval" if deviation > threshold else "verified"
        return status, {"unit_delta": str(delta), "total_delta": str(delta * order["quantity"]),
                        "deviation": str(deviation), "threshold": str(threshold)}

    @staticmethod
    def source(db, tenant, order_number):
        row = db.execute("SELECT evidence FROM reconciliation_sources WHERE tenant=? AND order_number=?",
                         (tenant, order_number)).fetchone()
        return json.loads(row["evidence"]) if row else None

    def start(self, tenant, owner, order_number):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            evidence = self.source(db, tenant, order_number)
            if evidence is None:
                raise KeyError(order_number)
            status, result = self.evaluate(evidence, date.today())
            run_id = uuid4().hex
            db.execute("INSERT INTO reconciliations VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                       (run_id, tenant, order_number, owner, status,
                        json.dumps(evidence, ensure_ascii=False), json.dumps(result, ensure_ascii=False)))
            return self.read(db, tenant, run_id)

    @staticmethod
    def read(db, tenant, run_id):
        row = db.execute("SELECT * FROM reconciliations WHERE tenant=? AND id=?", (tenant, run_id)).fetchone()
        if row is None:
            raise KeyError(run_id)
        item = dict(row)
        for key in ("evidence", "result", "decision"):
            if item[key] is not None:
                item[key] = json.loads(item[key])
        return item

    def change_demo_price(self, owner, run_id):
        """Only the synthetic PO-1042 can be changed, once per pending snapshot."""
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            task = self.read(db, "atlas", run_id)
            if task["owner"] != owner or task["order_number"] != "PO-1042":
                raise KeyError(run_id)
            current = self.source(db, "atlas", "PO-1042")
            if task["status"] != "awaiting_approval" or current != task["evidence"]:
                raise ValueError("任务已处理或订单已变化，请重新核对")
            order = current["order"]
            order["version"] = f"v{int(order['version'][1:]) + 1}"
            order["price"] = str(Decimal(order["price"]) + 1)
            db.execute("UPDATE reconciliation_sources SET evidence=? WHERE tenant=? AND order_number=?",
                       (json.dumps(current, ensure_ascii=False), "atlas", "PO-1042"))
            return order

    def decide(self, tenant, run_id, actor, action, comment):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            item = self.read(db, tenant, run_id)
            if item["owner"] == actor:
                raise PermissionError("申请人不能审批自己的核对任务")
            prior = item["decision"]
            if prior and (prior["actor"], prior["action"], prior["comment"]) == (actor, action, comment):
                return item
            if item["status"] != "awaiting_approval":
                raise ValueError("任务已处理或当前无需审批")
            current = self.source(db, tenant, item["order_number"])
            current_status, result = self.evaluate(current or {}, date.today())
            status = {"approve": "approved", "reject": "rejected", "requote": "needs_information"}[action]
            if action == "approve" and (current != item["evidence"] or current_status != "awaiting_approval"):
                status = "needs_recheck"
                item["result"]["recheck"] = {"reason": "审批依据变化或失效", "current": current,
                                             "current_status": current_status, "current_result": result}
            decision = {"actor": actor, "action": action, "comment": comment,
                        "recorded_on": date.today().isoformat()}
            db.execute("UPDATE reconciliations SET status=?, decision=?, result=? WHERE id=?",
                       (status, json.dumps(decision, ensure_ascii=False),
                        json.dumps(item["result"], ensure_ascii=False), run_id))
            return self.read(db, tenant, run_id)
