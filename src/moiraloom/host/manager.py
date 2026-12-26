"""Single-threaded host. The caller supplies authenticated principal IDs."""

import asyncio
import warnings
from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field, replace
from itertools import count, islice
from uuid import uuid4

from .. import commitments as tx
from .. import communication as comm
from .. import information as info
from ..actions import ActionRejected
from ..contracts.codec import Codec
from ..contracts.internal import Binding, BoundProposal, Scope
from ..contracts.messages import Decision, DecisionRequest
from ..controllers.agent import AgentController, AgentPlugin
from ..controllers.runner import Registry
from ..visibility.delivery import Delivery
from ..visibility.policy import InternalResult, ObservationPolicy
from ..visibility.projector import Projector
from ..world import World, WorldError, WorldRef, projection_context
from ..world.changes import ChangeSet
from ..world.query import Snapshot


@dataclass(frozen=True)
class Instance:
    world: World
    roles: tuple[str, ...]
    codec: Codec
    policy: ObservationPolicy
    select: Callable[[Snapshot, Scope], dict]
    resolve: Callable[[Snapshot, BoundProposal], ChangeSet | None]
    communication: comm.Communication | None = None
    commitments: tx.CommitmentService | None = None
    information: info.InformationService | None = None


@dataclass(frozen=True)
class Scenario:
    name: str
    version: str
    build: Callable[[WorldRef], Instance]


@dataclass
class _Session:
    scenario: Scenario
    instance: Instance
    registry: Registry
    binding: Binding
    delivery: Delivery
    pending: DecisionRequest | None = None
    paused: bool = False
    attached: bool = False
    policy_version: int = 1
    permissions: tuple | None = None
    inbox: comm.Inbox = field(default_factory=comm.Inbox)
    progress: dict = field(default_factory=dict)
    receipts: dict = field(default_factory=dict)
    running: bool = False


@dataclass(frozen=True)
class Checkpoint:
    """Host-only save. Treat facts, owner and progress as one trusted artifact."""

    scenario: tuple[str, str]
    principal: str
    role: str
    ref: WorldRef
    facts: bytes
    progress: tuple | None


class WorldManager:
    """One human binding per independent world. Lifecycle calls are host operations."""

    def __init__(self):
        self._sessions: dict[str, _Session] = {}
        self._epochs = count(2)

    def create(self, scenario: Scenario, principal: str, role: str) -> str:
        if not principal:
            raise ValueError("missing principal")
        key = uuid4().hex
        ref = WorldRef(key, "main")
        instance = scenario.build(ref)
        if instance.world.ref != ref or role not in instance.roles:
            raise ValueError("invalid world or role")
        binding = Binding(Scope(key, "main", role), principal, uuid4().hex, 1)
        registry = Registry(instance.codec)
        registry.bind(binding, 1)
        self._sessions[key] = _Session(
            scenario, instance, registry, binding, Delivery(binding, 1)
        )
        return key

    def _get(self, key, principal, *, active=True):
        session = self._sessions.get(key)
        if session is None or session.binding.principal_id != principal:
            raise PermissionError("NOT_AVAILABLE")
        if active and session.paused:
            raise RuntimeError("PAUSED")
        return session

    def pause(self, key, principal):
        session = self._get(key, principal)
        if session.attached or session.running:
            raise RuntimeError("DETACH_AGENTS_FIRST")
        session.registry.revoke(session.binding)
        session.delivery.revoke()
        session.pending = None
        session.paused = True

    def resume(self, key, principal):
        session = self._get(key, principal, active=False)
        if not session.paused:
            raise RuntimeError("ALREADY_RUNNING")
        self._rotate(session)
        session.paused = False

    def _rotate(self, session):
        session.delivery.revoke()
        old = session.binding
        binding = Binding(old.scope, old.principal_id, uuid4().hex, next(self._epochs))
        session.policy_version += 1
        session.registry.bind(binding, session.policy_version)
        session.binding = binding
        session.delivery = Delivery(binding, session.policy_version)
        session.inbox = comm.Inbox()
        session.pending = None
        session.receipts.clear()

    @staticmethod
    def _rights(app, role):
        root = app.world.head()
        return (
            comm.access(root, role) if app.communication else None,
            app.commitments.allowed(root, role) if app.commitments else None,
            app.information.permissions(root, role) if app.information else None,
        )

    def role_permissions(self, key, principal, role):
        """Trusted host only. Never expose another role's access stamp to players."""
        seat = self._get(key, principal)
        if role not in seat.instance.roles:
            raise ValueError("invalid role")
        return self._rights(seat.instance, role)

    def _sync(self, seat):
        rights = self._rights(seat.instance, seat.binding.scope.role_id)
        if seat.permissions is not None and seat.permissions != rights:
            self._rotate(seat)
        seat.permissions = rights

    def checkpoint(self, key, principal):
        seat = self._get(key, principal, active=False)
        if seat.running:
            raise RuntimeError("BUSY")
        world = seat.instance.world
        return Checkpoint(
            (seat.scenario.name, seat.scenario.version),
            principal,
            seat.binding.scope.role_id,
            world.ref,
            world.export(world.head().version),
            tuple(
                (role, tuple(sorted(progress.confirmed)))
                for role, progress in seat.progress.items()
            ),
        )

    def restore(self, scenario, principal, save, *, branch=None, backend="bucket"):
        if save.principal != principal or save.scenario != (
            scenario.name,
            scenario.version,
        ):
            raise PermissionError("NOT_AVAILABLE")
        app = scenario.build(save.ref)
        world = World.from_snapshot(app.world.catalog, save.facts, backend=backend)
        if world.ref != save.ref or save.role not in app.roles:
            raise ValueError("invalid checkpoint")
        if branch is not None:
            child = world.fork(
                world.head().version, WorldRef(world.ref.world_id, branch)
            )
            world = World.from_snapshot(
                world.catalog, world.export(child.version), backend=backend
            )
        if any(x.instance.world.ref == world.ref for x in self._sessions.values()):
            raise ValueError("branch already open")
        if save.progress is None:
            warnings.warn(
                "missing progress: visible history may repeat",
                RuntimeWarning,
                stacklevel=2,
            )
        key = uuid4().hex
        binding = Binding(
            Scope(world.ref.world_id, world.ref.branch_id, save.role),
            principal,
            uuid4().hex,
            next(self._epochs),
        )
        registry = Registry(app.codec)
        registry.bind(binding, 1)
        self._sessions[key] = _Session(
            scenario,
            replace(app, world=world),
            registry,
            binding,
            Delivery(binding, 1),
            progress={r: comm.Progress(set(ids)) for r, ids in save.progress or ()},
        )
        return key

    def conversations(self, key, principal):
        seat = self._get(key, principal)
        self._sync(seat)
        return seat.inbox.conversations(
            seat.instance.world.head(), seat.binding.scope.role_id
        )

    def history(self, key, principal, handle, cursor=None, limit=50):
        seat = self._get(key, principal)
        self._sync(seat)
        return seat.inbox.history(
            seat.instance.world.head(),
            seat.binding.scope.role_id,
            handle,
            cursor,
            limit,
        )

    def close(self, key, principal):
        session = self._get(key, principal, active=False)
        if not session.paused:
            self.pause(key, principal)
        del self._sessions[key]

    @staticmethod
    def _context(session):
        app = session.instance
        root = app.world.head()
        channels = {"tx"} if app.commitments else set()
        if app.information:
            channels.add("info")
        if app.communication:
            channels |= {
                room for room, _ in comm.rooms(root, session.binding.scope.role_id)
            }
            channels.add("comm.invites")
        return projection_context(
            root, session.binding, session.policy_version, channels, app.select
        )

    def transaction_result(self, key, principal, request_id):
        seat = self._get(key, principal)
        self._sync(seat)
        app = seat.instance
        if app.commitments:
            return app.commitments.lookup(
                app.world.head(), seat.binding.scope, request_id
            )

    def _information(self, key, principal, method, arg):
        seat = self._get(key, principal)
        self._sync(seat)
        app = seat.instance
        if not app.information:
            raise PermissionError("NOT_AVAILABLE")
        return getattr(app.information, method)(
            app.world.head(), self._context(seat), arg
        )

    def search(self, key, principal, spec):
        return self._information(key, principal, "search", spec)

    def explain(self, key, principal, handle):
        return self._information(key, principal, "explain", handle)

    def request(self, key, principal) -> DecisionRequest:
        session = self._get(key, principal)
        if session.running:
            raise RuntimeError("BUSY")
        return self._request(session)

    def _request(self, session):
        self._sync(session)
        if session.pending is not None:
            return session.pending
        ctx = self._context(session)
        app = session.instance
        root = app.world.head()
        policy = app.policy
        events = []
        if app.communication:
            policy = comm.Policy(app, root, session.inbox)
            scope = session.binding.scope
            progress = session.progress.setdefault(scope.role_id, comm.Progress())
            space = max(0, 20 - len(session.delivery.pending()))
            unseen = (
                e
                for e in session.inbox.events(root, scope, progress)
                if not session.delivery.lookup(e.event_id)
                and policy.observe(ctx, e) is not None
            )
            events = list(islice(unseen, space))
        if app.commitments:
            policy = tx.Policy(policy, app.commitments, root)
            scope = session.binding.scope
            progress = session.progress.setdefault(scope.role_id, comm.Progress())
            space = max(0, 20 - len(session.delivery.pending()))
            unseen_tx = (
                e
                for e in app.commitments.events(root, scope, progress.confirmed)
                if not session.delivery.lookup(e.event_id)
            )
            events = (list(islice(unseen_tx, space)) + events)[:space]
        if app.information:
            policy = info.Policy(policy, app.information, root)
            scope = session.binding.scope
            progress = session.progress.setdefault(scope.role_id, comm.Progress())
            space = max(0, 20 - len(session.delivery.pending()))
            unseen_info = (
                e
                for e in app.information.events(root, scope, progress.confirmed)
                if not session.delivery.lookup(e.event_id)
            )
            events = (list(islice(unseen_info, space)) + events)[:space]
        while True:
            try:
                request, targets = Projector(policy, app.codec).project(
                    ctx, events, session.delivery, can_wait=True
                )
                break
            except ValueError as error:
                if (
                    str(error) != "message too large"
                    or not events
                    or (len(events) == 1 and not session.delivery.pending())
                ):
                    raise
                events.pop()
        session.registry.register(ctx, request, targets)
        for event in events:
            oid = session.delivery.lookup(event.event_id)
            if oid:
                session.inbox.batch[oid] = event.event_id
        session.pending = request
        return request

    def respond(self, key, principal, decision: Decision):
        session = self._get(key, principal)
        self._sync(session)
        if session.running:
            raise RuntimeError("BUSY")
        cached = session.receipts.get(decision.request_id)
        if cached and cached[0] == decision:
            return cached[1]
        if session.pending is None or session.pending.request_id != decision.request_id:
            raise PermissionError("NOT_AVAILABLE")
        registry, binding = session.registry, session.binding
        registry.claim(binding, decision)
        result = self._commit(session, decision.request_id)
        session.receipts[decision.request_id] = (decision, result)
        return result

    def _commit(self, session, rid):
        registry, binding, app = session.registry, session.binding, session.instance
        proposal = registry.submit(binding, rid)
        reason, detail = "", {}
        root = app.world.head()
        if root.version.revision != proposal.base_revision:
            status = "refresh"
        elif proposal.kind == "wait":
            status = "accepted"
        elif (app.commitments and proposal.kind.startswith("tx.")) or (
            app.information and proposal.kind.startswith("info.")
        ):
            service = (
                app.information
                if proposal.kind.startswith("info.")
                else app.commitments
            )
            try:
                service.submit(
                    app.world,
                    proposal,
                    lambda p: (
                        registry.is_current(p.binding)
                        and p.policy_revision == session.policy_version
                    ),
                )
                status = "accepted"
            except ActionRejected as error:
                status, reason, detail = "rejected", str(error), error.detail
            except WorldError as error:
                status = "refresh" if str(error) == "STALE_BASE" else "rejected"
        else:
            resolver = (
                app.communication.resolve
                if app.communication and proposal.kind in comm.KINDS
                else app.resolve
            )
            change = resolver(root, proposal)
            if change is None:
                status = "rejected"
            else:
                app.world.commit(
                    change,
                    proposal=proposal,
                    authorize=lambda p: (
                        registry.is_current(p.binding)
                        and p.policy_revision == session.policy_version
                    ),
                )
                status = "accepted"
        receipt = Projector(app.policy, app.codec).receipt(
            self._context(session),
            session.delivery,
            proposal.request_id,
            InternalResult(status, reason, detail),
        )
        registry.complete(proposal, receipt)
        if status == "accepted" and (
            app.communication or app.commitments or app.information
        ):
            ids = [o.id for o in session.pending.observations]
            session.progress[binding.scope.role_id].confirm(
                session.inbox.batch[i] for i in ids
            )
            session.delivery.confirm(self._context(session), ids)
            session.inbox.batch.clear()
        session.pending = None
        return receipt

    async def delegate_turn(
        self, key, principal, plugin: AgentPlugin, profile: str, *, timeout=10.0
    ):
        """Temporarily hand the human seat to a new agent; never reuse its binding."""
        seat = self._get(key, principal)
        if seat.running or seat.attached:
            raise RuntimeError("BUSY")
        seat.running = True
        self._rotate(seat)
        try:
            async with AsyncExitStack() as stack:
                runtime = await plugin.open_runtime()
                stack.push_async_callback(runtime.close_runtime)
                await runtime.wait_ready()
                sid = uuid4().hex
                await runtime.open_session(sid, profile)
                stack.push_async_callback(runtime.close_session, sid)
                controller = AgentController(runtime, sid, seat.instance.codec)
                return await self._invoke(seat, controller, timeout)
        finally:
            self._rotate(seat)
            seat.running = False

    async def _invoke(self, seat, controller, timeout):
        rid = self._request(seat).request_id
        binding = seat.binding
        await seat.registry.invoke(binding, rid, controller, timeout=timeout)
        receipt = self._commit(seat, rid)
        await seat.registry.notify(binding, rid, controller)
        return receipt

    def advance(self, key, principal, tick):
        """Advance the scenario clock only between decisions."""
        seat = self._get(key, principal)
        if seat.running or seat.attached or seat.pending is not None:
            raise RuntimeError("BUSY")
        app = seat.instance
        if app.commitments is None:
            raise ValueError("scenario has no commitment clock")
        app.commitments.advance(app.world, tick)

    async def agent_step(self, key, principal, plugin, role, profile, *, timeout=60.0):
        """Run one ephemeral seat and release its binding before checkpointing."""
        async with self.agents(key, principal, plugin, {role: profile}) as run:
            (receipt,) = await run(timeout=timeout)
        return receipt

    @asynccontextmanager
    async def agents(
        self, key, principal, plugin: AgentPlugin, profiles: Mapping[str, str]
    ):
        """Trusted orchestration API. Yields a sequential round function."""
        owner = self._get(key, principal)
        profiles = dict(profiles)
        allowed = set(owner.instance.roles) - {owner.binding.scope.role_id}
        if not profiles or not profiles.keys() <= allowed:
            raise ValueError("invalid agent roles")
        if owner.attached:
            raise RuntimeError("BUSY")
        owner.attached = True

        seats = []
        active = False
        try:
            async with AsyncExitStack() as stack:
                runtime = await plugin.open_runtime()
                stack.push_async_callback(runtime.close_runtime)
                await runtime.wait_ready()
                for role, profile in profiles.items():
                    sid = uuid4().hex
                    await runtime.open_session(sid, profile)
                    stack.push_async_callback(runtime.close_session, sid)
                    binding = Binding(
                        replace(owner.binding.scope, role_id=role),
                        "agent:" + sid,
                        sid,
                        next(self._epochs),
                    )
                    owner.registry.bind(binding, 1)

                    delivery = Delivery(binding, 1)

                    seat = _Session(
                        owner.scenario,
                        owner.instance,
                        owner.registry,
                        binding,
                        delivery,
                        progress=owner.progress,
                    )
                    stack.callback(lambda seat=seat: seat.registry.revoke(seat.binding))
                    stack.callback(lambda seat=seat: seat.delivery.revoke())
                    seats.append(
                        (seat, AgentController(runtime, sid, owner.instance.codec))
                    )

                owner_task = asyncio.current_task()

                async def run_round(*, timeout=10.0):
                    nonlocal active
                    if (
                        asyncio.current_task() is not owner_task
                        or not active
                        or owner.running
                        or owner.pending is not None
                    ):
                        raise RuntimeError("NOT_READY")
                    owner.running = True
                    try:
                        results = []
                        for seat, controller in seats:
                            results.append(
                                await self._invoke(seat, controller, timeout)
                            )
                        return tuple(results)
                    except BaseException:
                        # Retire this group after failure. Never replay earlier commits.
                        active = False
                        raise
                    finally:
                        owner.running = False

                active = True
                try:
                    yield run_round
                finally:
                    active = False
        finally:
            owner.attached = False
