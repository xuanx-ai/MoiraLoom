"""World schema for role-based communication."""

from ..world import ComponentSpec, RelationSpec, WorldError
from ..world.changes import AddComponent, AddRelation, CreateEntity

COMPONENTS = {
    "comm_channel": ComponentSpec(dict(kind=str, history=str, enabled=bool)),
    "comm_conversation": ComponentSpec(dict(title=str, state=str, last_seq=int)),
    "comm_message": ComponentSpec(
        dict(
            seq=int,
            text=str,
            category=str,
            origin_branch=str,
            origin_revision=int,
            ordinal=int,
        )
    ),
    "comm_invite": ComponentSpec(dict(state=str, tenure=int)),
}


def edge(source=None, target=None, fields=None, limit=1):
    return RelationSpec(
        fields or {},
        source_requires=(source,) if source else (),
        target_requires=(target,) if target else (),
        max_out=limit,
    )


RELATIONS = {
    "comm_uses": edge("comm_conversation", "comm_channel"),
    "comm_member": edge(
        None,
        "comm_conversation",
        dict(state=str, rank=str, tenure=int, muted=bool),
        None,
    ),
    "comm_in": edge("comm_message", "comm_conversation"),
    "comm_author": edge("comm_message"),
    "comm_visible": edge("comm_message", None, dict(tenure=int), None),
    "comm_reply": edge("comm_message", "comm_message"),
    "comm_invitee": edge("comm_invite"),
    "comm_inviter": edge("comm_invite"),
    "comm_destination": edge("comm_invite", "comm_conversation"),
}

SPEECH = dict(conversation=str, speaker=str, text=str)
SCHEMAS = {
    "comm.text.v1": {"text": str},
    "comm.title.v1": {"title": str},
    "comm.empty.v1": {},
    "comm.speech.v1": SPEECH,
    "comm.reply.v1": dict(SPEECH, parent=str),
    "comm.invite.v1": {"inviter": str, "title": str},
}


def edges(root, entity, kind, direction="out"):
    return (
        root.relation(i)
        for i in sorted(root.members(direction, entity, "comm_" + kind))
    )


def target(root, entity, kind):
    link = next(edges(root, entity, kind), None)
    if link is None:
        raise WorldError("MISSING_COMM_LINK")
    return link.target


def data(root, entity, kind):
    return root.component(entity, "comm_" + kind).data


def member(root, role, room):
    ids = root.members("pair", "comm_member", role, room)
    return root.relation(next(iter(ids))) if ids else None


def link(source, kind, dest, fields=None):
    return AddRelation(
        f"{source}/{kind}/{dest}", "comm_" + kind, source, dest, fields or {}
    )


def room_ops(room, kind, title, members):
    yield CreateEntity(room)
    yield AddComponent(
        room, "comm_conversation", dict(title=title, state="open", last_seq=0)
    )
    yield link(room, "uses", "channel/" + kind)
    for role, rank in members.items():
        yield link(
            role, "member", room, dict(rank=rank, state="joined", tenure=1, muted=False)
        )


def channel_ops():
    for kind in ("direct", "group", "announcement"):
        channel = "channel/" + kind
        yield CreateEntity(channel)
        yield AddComponent(
            channel,
            "comm_channel",
            dict(kind=kind, history="current_tenure", enabled=True),
        )


def validate(root, affected):
    for key in affected:
        if root.component(key, "comm_conversation"):
            info = data(root, key, "conversation")
            channel = data(root, target(root, key, "uses"), "channel")
            kind = channel["kind"]
            members = list(edges(root, key, "member", "in"))
            if (
                info["state"] not in ("open", "closed")
                or info["last_seq"] < 0
                or kind not in ("direct", "group", "announcement")
                or channel["history"] != "current_tenure"
            ):
                raise WorldError("INVALID_ROOM")
            if kind == "direct" and (
                len(members) != 2 or any(e.data["state"] != "joined" for e in members)
            ):
                raise WorldError("INVALID_DIRECT")
            if (
                kind == "group"
                and info["state"] == "open"
                and sum(
                    e.data["rank"] == "owner" and e.data["state"] == "joined"
                    for e in members
                )
                != 1
            ):
                raise WorldError("INVALID_OWNER")
            for e in members:
                if (
                    e.data["state"] not in ("joined", "invited", "left", "banned")
                    or e.data["tenure"] < 0
                    or e.data["rank"] not in ("member", "owner", "publisher", "reader")
                ):
                    raise WorldError("INVALID_MEMBER")
            seqs = [
                data(root, e.source, "message")["seq"]
                for e in edges(root, key, "in", "in")
            ]
            if (
                sorted(seqs) != list(range(1, len(seqs) + 1))
                or len(seqs) != info["last_seq"]
            ):
                raise WorldError("INVALID_SEQUENCE")
        if root.component(key, "comm_message"):
            room = target(root, key, "in")
            author = target(root, key, "author")
            if not root.members("pair", "comm_visible", key, author):
                raise WorldError("MISSING_AUTHOR")
            for e in edges(root, key, "reply"):
                if (
                    target(root, e.target, "in") != room
                    or data(root, e.target, "message")["seq"]
                    >= data(root, key, "message")["seq"]
                ):
                    raise WorldError("INVALID_REPLY")
        if root.component(key, "comm_invite"):
            for k in ("invitee", "inviter", "destination"):
                target(root, key, k)
