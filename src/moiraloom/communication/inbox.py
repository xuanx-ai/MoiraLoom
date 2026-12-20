"""Per-binding handles and public projections. Consumption belongs to a role."""

from dataclasses import dataclass, field
from secrets import token_urlsafe

from ..contracts.messages import freeze
from ..visibility.policy import EventRef, ObservationDraft, OptionDraft
from .actions import invitations, label, rooms, visible
from .catalog import data, edges, target


@dataclass
class Progress:
    confirmed: set[str] = field(default_factory=set)

    def confirm(self, ids):
        self.confirmed.update(ids)


@dataclass(frozen=True)
class HistoryPage:
    items: tuple
    next_cursor: str | None

    @property
    def has_more(self):
        return self.next_cursor is not None


@dataclass
class Inbox:
    handles: dict = field(default_factory=dict)
    cursors: dict = field(default_factory=dict)
    batch: dict = field(default_factory=dict)

    def handle(self, key):
        if key not in self.handles:
            self.handles[key] = token_urlsafe()
        return self.handles[key]

    def conversations(self, root, role):
        return {
            self.handle(room): label(root, room, role) for room, _ in rooms(root, role)
        }

    def messages(self, root, role):
        ids = (
            e.source
            for e in edges(root, role, "visible", "in")
            if visible(root, role, e.source)
        )
        return sorted(
            ids,
            key=lambda key: (
                target(root, key, "in"),
                data(root, key, "message")["seq"],
            ),
        )

    def render(self, root, role, key):
        speaker = target(root, key, "author")
        room = target(root, key, "in")
        body = dict(
            conversation=self.handle(room),
            speaker=speaker,
            text=data(root, key, "message")["text"],
        )
        reply = next(edges(root, key, "reply"), None)
        if reply and visible(root, role, reply.target):
            body["parent"] = self.handle(reply.target)
        return body

    def history(self, root, role, handle, cursor=None, limit=50):
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("limit")
        allowed = {self.handle(room): room for room, _ in rooms(root, role)}
        if handle not in allowed:
            raise PermissionError("NOT_AVAILABLE")
        offset = 0
        if cursor is not None:
            entry = self.cursors.get(cursor)
            if not entry or entry[:2] != (handle, root.version):
                raise PermissionError("NOT_AVAILABLE")
            offset = entry[2]
        keys = [
            m
            for m in self.messages(root, role)
            if target(root, m, "in") == allowed[handle]
        ]
        page = tuple(
            freeze(
                dict(self.render(root, role, m), id=self.handle(m), source_kind="claim")
            )
            for m in keys[offset : offset + limit]
        )
        nxt = None
        if offset + limit < len(keys):
            nxt = token_urlsafe()
            self.cursors[nxt] = (handle, root.version, offset + limit)
        return HistoryPage(page, nxt)

    def events(self, root, scope, progress):
        role = scope.role_id
        for inv, room in invitations(root, role):
            if inv not in progress.confirmed:
                yield EventRef(
                    inv,
                    frozenset([scope]),
                    "comm.invites",
                    dict(
                        inviter=target(root, inv, "inviter"),
                        title=label(root, room, role),
                    ),
                )
        for key in self.messages(root, role):
            if key in progress.confirmed or target(root, key, "author") == role:
                continue
            room = target(root, key, "in")
            yield EventRef(key, frozenset([scope]), room, self.render(root, role, key))


class Policy:
    def __init__(self, app, root, inbox):
        self.app = app
        self.root = root
        self.inbox = inbox
        self.facts = app.policy.facts
        self.feedback = app.policy.feedback
        self._drafts = {}

    def observe(self, ctx, event):
        # Byte-budget retries must not invoke a scenario hook twice.
        if event.event_id not in self._drafts:
            notify = self.app.communication.notify
            self._drafts[event.event_id] = (
                self._draft(event) if notify is None or notify(ctx, event) else None
            )
        return self._drafts[event.event_id]

    @staticmethod
    def _draft(event):
        if event.channel == "comm.invites":
            return ObservationDraft("comm.invite.v1", event.data, "record")
        schema = "comm.reply.v1" if "parent" in event.data else "comm.speech.v1"
        return ObservationDraft(schema, event.data, "claim", event.data["speaker"])

    def options(self, ctx, view):
        role = ctx.binding.scope.role_id
        base = list(self.app.policy.options(ctx, view))
        yield from base
        options = list(self.app.communication.options(self.root, role))
        yield from options
        writable = {
            room
            for room, _ in rooms(self.root, role)
            if data(self.root, room, "conversation")["state"] == "open"
            and data(self.root, target(self.root, room, "uses"), "channel")["kind"]
            != "announcement"
        }
        remaining = min(10, self.app.codec.max_options - len(base) - len(options))
        # Reply targets remain private. Offer recent messages first.
        for key in reversed(self.inbox.messages(self.root, role)):
            room = target(self.root, key, "in")
            if remaining <= 0:
                break
            if room in writable:
                remaining -= 1
                text = self.inbox.handle(key)[:8]
                yield OptionDraft(
                    "reply_message",
                    f"回复 {label(self.root, room, role)} · {text}",
                    "comm.text.v1",
                    key,
                )
