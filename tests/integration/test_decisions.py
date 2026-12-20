import asyncio
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from fixture_host import A, B, CODEC, Host, event
from moiraloom.contracts.codec import Codec
from moiraloom.contracts.internal import Scope
from moiraloom.controllers.checkpoint import StateFormat
from moiraloom.contracts.messages import Decision, Observation, View
from moiraloom.controllers.runner import DecisionError
from moiraloom.controllers.scripted import ScriptedController


def test_C01_round_trip():
    samples = json.loads(r'''[
  {
    "v": 1,
    "type": "decision_request",
    "request_id": "rq_41",
    "view": {
      "token": "vt_m8",
      "schema": "water.view.v1",
      "facts": {
        "station": "North"
      }
    },
    "observations": [
      {
        "id": "ob_f2",
        "schema": "social.message.v1",
        "data": {
          "text": "水库还剩 100 单位水。"
        },
        "source": {
          "ref": "src_k3",
          "kind": "claim",
          "label": "巡查员"
        }
      }
    ],
    "options": [
      {
        "id": "op_p9",
        "kind": "water.inspect",
        "label": "请求核验",
        "args_schema": "water.empty.v1"
      }
    ],
    "can_wait": true
  },
  {
    "v": 1,
    "type": "decision",
    "request_id": "rq_41",
    "view_token": "vt_m8",
    "mode": "choose",
    "option_id": "op_p9",
    "args": {}
  },
  {
    "v": 1,
    "type": "receipt",
    "request_id": "rq_41",
    "status": "accepted",
    "code": "REQUEST_RECORDED"
  }
]''')
    for sample in samples:
        assert json.loads(CODEC.encode(CODEC.decode(json.dumps(sample)))) == sample
    h = Host()
    r = h.issue(event())
    choose = h.choose()
    wait = Decision(r.request_id, r.view.token, "wait")
    h.registry.claim(h.binding, choose)
    for message in (r, choose, wait, h.finish()):
        assert CODEC.decode(CODEC.encode(message)) == message
    assert "args" not in json.loads(CODEC.encode(wait))
    with pytest.raises(ValueError):
        replace(wait, args={})


def test_C02_closed_input():
    h = Host()
    r = h.issue(can_wait=False)
    valid = json.loads(CODEC.encode(h.choose()))
    for raw in ['{"v":1,"v":1}', json.dumps(dict(valid, v=True)),
                json.dumps(dict(valid, v=2)), json.dumps(dict(valid, role_id="B")),
                json.dumps(dict(valid, target="another")), json.dumps(dict(valid, args=None)),
                json.dumps(dict(valid, args={"x": 2**53})),
                json.dumps(dict(valid, args={"x": float("inf")})),
                '{"x":' + '['*20 + '0' + ']'*20 + '}']:
        with pytest.raises(ValueError):
            CODEC.decode(raw)
    with pytest.raises(ValueError):
        Codec(CODEC.schemas, max_bytes=8).encode(r)
    with pytest.raises(ValueError):
        CODEC.schemas.check("offer.v1", {"amount": True})
    for response in [h.choose({"amount": 1}), replace(h.choose(), option_id="foreign"),
                     Decision(r.request_id, r.view.token, "wait")]:
        with pytest.raises(DecisionError):
            h.registry.claim(h.binding, response)
    assert not h.commits and h.item.state == "pending"


def test_C03_immutable_nested_values():
    data = {"items": [{"count": 2}]}
    x, y = [View("token", "nested", data) for _ in range(2)]
    data["items"][0]["count"] = 5
    with pytest.raises(TypeError):
        x.facts["items"][0]["count"] = 4
    assert y.facts["items"][0]["count"] == 2
    h = Host()
    r = h.issue(event())
    with pytest.raises(TypeError):
        r.observations[0].data["text"] = "changed"
    assert h.item.request.observations[0].data["text"] == "100 units remain"


def visible(request):
    data = json.loads(CODEC.encode(request))
    del data["request_id"], data["view"]["token"]
    for entry in data["observations"] + data["options"]:
        del entry["id"]
        if "source" in entry:
            del entry["source"]["ref"]
    return data


class RecordingAgent:
    async def decide(self, request):
        self.prompt = json.dumps(visible(request), sort_keys=True)
        return Decision(request.request_id, request.view.token, "choose", request.options[0].id, {})


def test_V01_hidden_storage():
    prompts = []
    for count in (10, 100):
        h = Host({"actual": count}, revision=count)
        h.issue(event())
        agent = RecordingAgent()
        asyncio.run(h.run(agent))
        prompts.append(agent.prompt)
    assert prompts[0] == prompts[1] and "actual" not in prompts[0]


def test_V02_source_identity_and_ack_prefix():
    h = Host()
    events = event(), event("e2", sender="witness"), event()
    r = h.issue(*events)
    first, second = r.observations
    assert first.data == second.data and first.source != second.source
    h.delivery.confirm(h.ctx, [second.id])
    assert h.delivery.position == 0 and h.delivery.pending() == (first,)
    h.registry.claim(h.binding, h.choose())
    h.finish()
    assert h.issue(*events).observations == (first,)
    h.acknowledge()
    assert h.delivery.position == 2
    assert not h.delivery.pending()


def test_V03_no_side_channel():
    h = Host()
    r = h.issue(event("private", recipient=B), event("edge", hidden=True),
                event(attachment={"secret": "hidden"}))
    assert visible(r) == visible(Host().issue(event()))
    bad = Host()
    bad.projector.policy.observe = lambda *_: None
    bad.projector.policy.facts = lambda _: ("unknown", {})
    with pytest.raises(ValueError):
        bad.issue(event())
    assert not bad.delivery.pending()
    with pytest.raises(ValueError):
        CODEC.encode(replace(r, observations=(Observation("x", "unknown", {}),)))


def test_V04_reconnect_after_revocation():
    h = Host()
    old = h.issue(event())
    previous = Notes()
    asyncio.run(previous.decide(old))
    assert previous.notes
    delivery, ctx, answer = h.delivery, h.ctx, h.choose()
    h.bind(2, channels=())
    assert h.issue(event()).observations == ()
    assert not delivery.pending()
    with pytest.raises(PermissionError):
        h.projector.project(ctx, [event()], delivery)
    with pytest.raises(DecisionError):
        h.registry.claim(ctx.binding, answer)
    assert old.observations and not h.request.observations
    fresh = Notes()
    asyncio.run(h.run(fresh))
    assert not fresh.notes and previous.notes


def test_V05_one_house():
    results = []
    for limit, offers in [(900000, []), (960000, [930000])]:
        h = Host({"price": 1000000, "budget": 950000, "B": limit, "offers": offers},
                 revision=len(offers))
        r = h.issue(event(text="Offer of 930000 reported", sender="broker"))
        h.registry.claim(h.binding, h.choose({"amount": 890000}))
        receipt = h.finish("rejected")
        results.append((visible(r), receipt.code, receipt.detail))
    assert results[0] == results[1]
    assert "offers" not in results[0][0]["view"]["facts"]


def test_D01_competing_claims():
    async def exercise():
        h = Host()
        r = h.issue()
        gate = asyncio.Event()

        async def claim():
            await gate.wait()
            return h.registry.claim(h.binding, h.choose())

        tasks = [asyncio.create_task(claim()) for _ in range(2)]
        gate.set()
        left, right = await asyncio.gather(*tasks)
        assert left is right and left.state == "claimed"
        receipt = h.finish()
        assert h.registry.claim(h.binding, h.choose()).receipt == receipt
        with pytest.raises(DecisionError, match="ALREADY_DECIDED"):
            h.registry.claim(h.binding, Decision(r.request_id, r.view.token, "wait"))
        assert len(h.commits) == 1
    asyncio.run(exercise())


def test_D02_late_response():
    async def exercise():
        started, resume = asyncio.Event(), asyncio.Event()

        class Slow:
            async def decide(self, request):
                started.set()
                await resume.wait()
                return Decision(request.request_id, request.view.token, "wait")

        for end in ("rebind", "expired"):
            h = Host()
            r = h.issue()
            task = asyncio.create_task(h.registry.invoke(h.binding, r.request_id, Slow()))
            await asyncio.wait_for(started.wait(), timeout=2)
            if end == "rebind":
                h.bind(2)
            else:
                h.registry.end(h.item, "expired")
            h.issue()
            resume.set()
            with pytest.raises(DecisionError, match="NOT_AVAILABLE"):
                await task
            assert h.item.state == "pending" and not h.commits
            await h.run(ScriptedController("water.inspect"))
            started.clear()
            resume.clear()
    asyncio.run(exercise())


def test_D03_recovery():
    class Subscriber:
        calls = 0

        async def on_receipt(self, receipt):
            self.calls += 1
            if self.calls == 1:
                raise ConnectionError

    h = Host()
    rid = h.issue().request_id
    h.registry.claim(h.binding, h.choose())
    first = h.registry.submit(h.binding, rid)
    h.apply(first)  # Delivery succeeded but acknowledgement was lost.
    h.finish()
    assert len(h.commits) == 1
    sub = Subscriber()
    with pytest.raises(ConnectionError):
        asyncio.run(h.registry.notify(h.binding, rid, sub))
    for _ in range(2):
        asyncio.run(h.registry.notify(h.binding, rid, sub))
    assert sub.calls == 2 and len(h.commits) == 1


def test_D04_outcomes():
    class Broken:
        async def decide(self, request):
            raise RuntimeError("private details")

    h = Host()
    h.issue()
    h.registry.claim(h.binding, h.choose())
    assert h.finish("rejected").status == "rejected"
    h.issue()
    asyncio.run(h.run(ScriptedController("absent")))
    assert h.item.proposal.kind == "wait"
    for timeout, reason, state in [(0, "TIMEOUT", "expired"),
                                   (None, "CONTROLLER_FAILED", "failed")]:
        rid = h.issue().request_id
        with pytest.raises(DecisionError, match=reason):
            asyncio.run(h.registry.invoke(h.binding, rid, Broken(), timeout=timeout))
        assert h.item.state == state
    assert len(h.commits) == 2


class Notes:
    def __init__(self):
        self.notes = []
        self.delivered = set()
        self.subscriptions = []

    async def decide(self, request):
        for obs in request.observations:
            if obs.id not in self.delivered:
                self.notes.append(obs.data["text"])
                self.delivered.add(obs.id)
        return await ScriptedController("water.inspect").decide(request)

    def export_state(self):
        return {"notes": self.notes, "delivered": sorted(self.delivered)}

    def restore_state(self, state):
        self.notes = state["notes"]
        self.delivered = set(state["delivered"])


def test_D05_fork():
    parent = Host()
    controller = Notes()
    controller.subscriptions.append("parent")
    parent.issue(event(text="first"))
    asyncio.run(parent.run(controller))
    fmt = StateFormat("notes", "1", "config", "notes.v1")
    saved = fmt.capture(controller, A, parent.delivery.position)
    child = Host(scope=Scope("world", "fork", "A"))
    with pytest.raises(PermissionError):
        fmt.restore(saved, A, Notes, authorized=False)
    with pytest.raises(ValueError):
        replace(fmt, version="2").restore(saved, A, Notes, authorized=True)
    assert fmt.restore(saved, A, Notes, authorized=True)[1] == 1
    other, position = fmt.restore(saved, child.scope, Notes, authorized=True, fork=True)
    assert position == 0 and not other.subscriptions
    other.subscriptions.append("child")
    parent.issue(event("next", "parent"))
    child.issue(event("next", "child", child.scope))
    asyncio.run(child.run(other))
    assert parent.delivery.pending() and not child.delivery.pending()
    asyncio.run(parent.run(controller))
    assert controller.notes == ["first", "parent"]
    assert other.notes == ["first", "child"]
    assert controller.subscriptions == ["parent"]
    assert saved.state["notes"] == ("first",)
    assert parent.delivery.position == 2 and child.delivery.position == 1
    assert parent.request.view.token != child.request.view.token


def test_I01_interchangeable_controllers():
    class HumanStub:
        async def decide(self, request):
            return Decision(request.request_id, request.view.token, "choose",
                            request.options[int("1") - 1].id, {})

    results = []
    for actor in (HumanStub(), ScriptedController("water.inspect"), RecordingAgent()):
        h = Host({"private": "never sent"})
        r = h.issue(event())
        receipt = asyncio.run(h.run(actor))
        p = h.item.proposal
        assert b"never sent" not in CODEC.encode(r)
        results.append((visible(r), p.kind, p.target, p.validated_args, receipt.code))
    assert results[0] == results[1] == results[2]


def test_I02_stdlib_only():
    path = Path(__file__).with_name("isolated.py")
    result = subprocess.run([sys.executable, "-I", "-S", str(path)],
                            capture_output=True, text=True, check=True)
    assert "REQUEST_RECORDED" in result.stdout


def test_timeout_suppressed_cancellation():
    async def scenario():
        stopped = asyncio.Event()

        class Defiant:
            async def decide(self, request):
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    stopped.set()
                    return Decision(request.request_id, request.view.token, "wait")

        h = Host()
        rid = h.issue().request_id
        with pytest.raises(DecisionError, match="TIMEOUT"):
            await h.registry.invoke(h.binding, rid, Defiant(), timeout=0.01)
        await asyncio.wait_for(stopped.wait(), timeout=1)
        assert h.item.state == "expired" and h.item.proposal is None
    asyncio.run(scenario())


def test_revoke_after_submit():
    h = Host()
    r = h.issue()
    h.registry.claim(h.binding, h.choose())
    proposal = h.registry.submit(h.binding, r.request_id)
    h.bind(2)
    assert h.apply(proposal).status == "rejected"
    with pytest.raises(DecisionError, match="BUSY"):
        h.issue()
    with pytest.raises(DecisionError, match="NOT_AVAILABLE"):
        h.registry.claim(proposal.binding, h.choose())


def test_scripted_replay_and_new_request():
    h = Host()
    actor = Notes()
    r = h.issue(event())
    asyncio.run(actor.decide(r))
    asyncio.run(h.run(actor))
    assert actor.notes == ["100 units remain"]
    assert not h.issue(event()).observations
