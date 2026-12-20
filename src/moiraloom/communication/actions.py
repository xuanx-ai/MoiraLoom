"""Action eligibility is evaluated again against the submission snapshot."""

import json
from collections.abc import Callable
from dataclasses import dataclass

from ..contracts.internal import ProjectionContext
from ..visibility.policy import EventRef, OptionDraft
from ..world.changes import (
    AddComponent,
    ChangeSet,
    CreateEntity,
    ReplaceComponent,
    ReplaceRelation,
)
from .catalog import data, edges, link, member, room_ops, target

KINDS = {
    "send_message",
    "publish",
    "reply_message",
    "create_group",
    "invite",
    "accept",
    "decline",
    "revoke_invite",
    "leave",
    "remove",
    "ban",
    "close",
}


def option(kind, label, *args):
    schema = (
        "text"
        if kind in ("send_message", "reply_message", "publish")
        else "title"
        if kind == "create_group"
        else "empty"
    )
    return OptionDraft(kind, label, "comm." + schema + ".v1", json.dumps(args))


def rooms(root, role):
    for edge in edges(root, role, "member"):
        room = edge.target
        channel = target(root, room, "uses")
        if edge.data["state"] == "joined" and data(root, channel, "channel")["enabled"]:
            yield room, edge


def visible(root, role, message):
    room = target(root, message, "in")
    m = member(root, role, room)
    if (
        not m
        or m.data["state"] != "joined"
        or not data(root, target(root, room, "uses"), "channel")["enabled"]
    ):
        return False
    return any(
        root.relation(i).data["tenure"] == m.data["tenure"]
        for i in root.members("pair", "comm_visible", message, role)
    )


def invitations(root, role, kind="invitee"):
    for e in edges(root, role, kind, "in"):
        inv = e.source
        room = target(root, inv, "destination")
        if (
            data(root, inv, "invite")["state"] == "pending"
            and data(root, room, "conversation")["state"] == "open"
            and data(root, target(root, room, "uses"), "channel")["enabled"]
        ):
            yield inv, room


def access(root, role):
    return (
        tuple(
            (
                room,
                e.last_change,
                root.component(target(root, room, "uses"), "comm_channel").last_change,
            )
            for room, e in rooms(root, role)
        ),
        tuple(invitations(root, role)),
    )


def label(root, room, role):
    if data(root, target(root, room, "uses"), "channel")["kind"] == "direct":
        return "私信 " + next(
            e.source for e in edges(root, room, "member", "in") if e.source != role
        )
    return data(root, room, "conversation")["title"]


@dataclass(frozen=True)
class Communication:
    contacts: dict[str, tuple[str, ...]]
    creators: tuple[str, ...] = ()
    notify: Callable[[ProjectionContext, EventRef], bool] | None = None

    def options(self, root, role):
        for inv, room in invitations(root, role):
            title = label(root, room, role)
            yield option("accept", "接受邀请 " + title, inv)
            yield option("decline", "拒绝邀请 " + title, inv)
        for room, m in rooms(root, role):
            if data(root, room, "conversation")["state"] != "open":
                continue
            title = label(root, room, role)
            kind = data(root, target(root, room, "uses"), "channel")["kind"]
            if kind == "announcement":
                if m.data["rank"] == "publisher":
                    yield option("publish", "发布 " + title, room)
                continue
            yield option("send_message", title, room)
            if kind != "group":
                continue
            if m.data["rank"] != "owner":
                yield option("leave", "退出 " + title, room)
                continue
            yield option("close", "关闭 " + title, room)
            for other in self.contacts.get(role, ()):
                old = member(root, other, room)
                if other != role and (not old or old.data["state"] == "left"):
                    yield option("invite", f"邀请 {other} · {title}", room, other)
            for e in edges(root, room, "member", "in"):
                if e.source != role and e.data["state"] == "joined":
                    yield option("remove", f"移出 {e.source} · {title}", room, e.source)
                    yield option("ban", f"禁止 {e.source} · {title}", room, e.source)
            for inv, dest in invitations(root, role, "inviter"):
                if room == dest:
                    yield option(
                        "revoke_invite",
                        f"撤回邀请 {target(root, inv, 'invitee')} · {title}",
                        inv,
                    )
        # Bound management options in the small-market template.
        owned = sum(
            m.data["rank"] == "owner"
            and data(root, room, "conversation")["state"] == "open"
            for room, m in rooms(root, role)
        )
        if (
            role in self.creators
            and owned < 5
            and data(root, "channel/group", "channel")["enabled"]
        ):
            yield option("create_group", "新建谈判群")

    def resolve(self, root, p):
        role = p.binding.scope.role_id
        kind = p.kind
        if kind == "reply_message":
            msg = p.target
            if (
                not msg
                or not root.component(msg, "comm_message")
                or not visible(root, role, msg)
            ):
                return None
            room = target(root, msg, "in")
            if not any(
                o.kind == "send_message" and json.loads(o.target) == [room]
                for o in self.options(root, role)
            ):
                return None
        else:
            if not any(
                o.kind == kind and o.target == p.target
                for o in self.options(root, role)
            ):
                return None
            args = json.loads(p.target)
        key = "comm/" + p.request_id
        ops = []
        if kind in ("send_message", "publish", "reply_message", "create_group"):
            create = kind == "create_group"
            text = p.validated_args["title" if create else "text"].strip()
            if (
                not text
                or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in text)
                or len(text) > (60 if create else 1000)
            ):
                return None
            if create:
                if text.startswith("私信 ") or any(
                    text == label(root, r, role) for r, _ in rooms(root, role)
                ):
                    return None
                ops.extend(room_ops(key, "group", text, {role: "owner"}))
            else:
                if kind != "reply_message":
                    room = args[0]
                info = data(root, room, "conversation")
                seq = info["last_seq"] + 1
                ops.extend(
                    [
                        ReplaceComponent(
                            room, "comm_conversation", dict(info, last_seq=seq)
                        ),
                        CreateEntity(key),
                        AddComponent(
                            key,
                            "comm_message",
                            dict(
                                seq=seq,
                                text=text,
                                category="speech",
                                origin_branch=root.version.ref.branch_id,
                                origin_revision=root.version.revision + 1,
                                ordinal=0,
                            ),
                        ),
                        link(key, "in", room),
                        link(key, "author", role),
                    ]
                )
                if kind == "reply_message":
                    ops.append(link(key, "reply", msg))
                for e in edges(root, room, "member", "in"):
                    if e.data["state"] == "joined":
                        ops.append(
                            link(key, "visible", e.source, {"tenure": e.data["tenure"]})
                        )
        elif kind == "invite":
            room, other = args
            old = member(root, other, room)
            tenure = old.data["tenure"] if old else 0
            fields = dict(rank="member", state="invited", muted=False, tenure=tenure)
            ops.extend(
                [
                    CreateEntity(key),
                    AddComponent(
                        key, "comm_invite", dict(state="pending", tenure=tenure)
                    ),
                    link(key, "inviter", role),
                    link(key, "invitee", other),
                    link(key, "destination", room),
                    ReplaceRelation(old.relation_id, fields)
                    if old
                    else link(other, "member", room, fields),
                ]
            )
        elif kind in ("accept", "decline", "revoke_invite"):
            inv = args[0]
            ops.extend(finish_invite(root, inv, kind))
        elif kind == "close":
            room = args[0]
            ops.append(
                ReplaceComponent(
                    room,
                    "comm_conversation",
                    dict(data(root, room, "conversation"), state="closed"),
                )
            )
            for e in edges(root, room, "destination", "in"):
                if data(root, e.source, "invite")["state"] == "pending":
                    ops.extend(finish_invite(root, e.source, "revoke_invite"))
        else:
            m = member(root, role if kind == "leave" else args[1], args[0])
            ops.append(
                ReplaceRelation(
                    m.relation_id,
                    dict(m.data, state="banned" if kind == "ban" else "left"),
                )
            )
        return ChangeSet(root.version, p.request_id, ops)


def finish_invite(root, inv, kind):
    old = data(root, inv, "invite")
    m = member(root, target(root, inv, "invitee"), target(root, inv, "destination"))
    state = {"accept": "accepted", "decline": "declined", "revoke_invite": "revoked"}[
        kind
    ]
    yield ReplaceComponent(inv, "comm_invite", dict(old, state=state))
    yield ReplaceRelation(
        m.relation_id,
        dict(
            m.data,
            state="joined" if kind == "accept" else "left",
            tenure=old["tenure"] + int(kind == "accept"),
        ),
    )
