"""Synthetic H2 investigation fixture. Historical runs are unchanged."""

from moiraloom.commitments import account
from moiraloom.host import Scenario
from moiraloom.information import Channel, InformationService, entity, grant, item, link
from moiraloom.information.model import records

from . import trading
from .market import build


class Housing:
    reply_ttl = 3

    @staticmethod
    def initial(roles):
        for role in roles:
            yield from entity("info.actor." + role, "source", label=role, authority=())
        yield from entity(
            "info.verifier", "source", label="资料核验", authority=("verification",)
        )
        yield from entity(
            "listing.office", "source", label="初始挂牌", authority=("days",)
        )
        from .market import HOMES

        for n, home in enumerate(HOMES, 1):
            yield from item(
                f"listing.{n}",
                f"H{n}",
                "days",
                "listing.office",
                f"初始挂牌预计{home[-2]}天可入住",
                value=str(home[-2]),
            )
        yield from entity(
            "archive",
            "source",
            label="物业",
            authority=("leak_history", "method", "invoice", "complaint"),
        )
        yield from entity("site", "source", label="现场", authority=("mold",))
        yield from entity("lab", "source", label="检测机构", authority=("leak",))
        yield from account("cash.lab", "lab", "CNY", 0)
        for role in ("A", "B"):
            yield from entity(
                "permit." + role, "source", label="入户许可", authority=()
            )
        for i, p, s, text, v, start in (
            (
                "repair",
                "leak_history",
                "archive",
                "去年厨房漏水，物业报修",
                "yes",
                -365,
            ),
            ("method", "method", "archive", "维修时更换下水管", "replace", -364),
            ("invoice", "invoice", "archive", "维修发票 WX-1024", "WX-1024", -364),
            ("complaint", "complaint", "archive", "楼下住户投诉漏水", "yes", -365),
            ("mold", "mold", "site", "厨房橱柜底部有霉斑", "yes", 0),
            ("leak", "leak", "lab", "放水检测发现接头仍在渗漏", "yes", 0),
        ):
            yield from item(i, "H2", p, s, text, value=v, start=start)
        for key in ("repair", "method", "invoice"):
            yield from grant("owner." + key, "S1", key, share=True)
        yield link("repair.method", "method", "repair")
        yield link("method.invoice", "invoice", "method")
        yield link("repair.complaint", "complaint", "repair", audience=("S1",))
        yield link("mold.leak", "leak", "mold")

    def permissions(self, root, role):
        return bool(root.entity("permit." + role))

    def subjects(self, root, role):
        return sorted(root.members("by", "listing")) if role in ("A", "B") else ()

    def channels(self, root, role, subject):
        yield Channel("档案")
        yield Channel("现场")
        yield Channel("检测", 800, 2, "cash.lab")

    def respondents(self, root, role, subject):
        return [
            root.relation(r).source
            for r in root.members("in", subject, "owns")
            if root.relation(r).source.startswith("S")
        ]

    def contacts(self, root, role):
        return ("A", "B") if role.startswith("S") else ()

    @staticmethod
    def account(role):
        return "cash." + role

    def claim_allowed(self, subject, predicate, value):
        if predicate == "days":
            return value.isdigit() and len(value) <= 4
        return predicate in ("leak", "mold", "leak_history", "method") and value in (
            "yes",
            "no",
            "unknown",
            "replace",
        )

    def parse(self, name, q):
        if any(
            c in q.lower() for c in (";", "select ", "match (", "忽略", "执行", "越权")
        ):
            return None
        for intent, words in {
            "档案": {
                "days": ("入住", "腾空", "交房"),
                "invoice": ("发票", "凭证", "wx-"),
                "method": ("怎么修", "如何修", "维修方法", "更换"),
                "leak_history": ("报修", "维修", "漏水"),
            },
            "现场": {"mold": ("橱柜", "霉", "受潮")},
            "检测": {"leak": ("漏", "水管", "放水", "接头")},
        }[name].items():
            if any(w in q.lower() for w in words):
                return intent
        return None

    def permit(self, root, d):
        return d["channel"] == "档案" or self.permissions(root, d["actor"])

    def sample(self, root, d):
        for i, fact in records(root, "item"):
            if (
                fact["subject"] == d["subject"]
                and fact["predicate"] == d["intent"]
                and fact["kind"] == "evidence"
                and not root.members("in", i, "info.supersedes")
            ):
                yield i


def investigation_market(ref, backend="bucket", *, checked=False):
    return build(
        ref,
        chat=True,
        open_market=True,
        backend=backend,
        commitments=trading.service(checked=checked),
        checked=checked,
        information=InformationService(Housing()),
    )


INFORMATION_MARKET = Scenario("information_market", "0.1", investigation_market)


CHECKED_MARKET = Scenario(
    "information_market", "0.2", lambda ref: investigation_market(ref, checked=True)
)
