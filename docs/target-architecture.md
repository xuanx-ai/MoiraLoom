# MoiraLoom Framework Architecture

English · [简体中文](target-architecture.zh-CN.md)

Design draft for framework developers, scenario authors, simulation model authors, and application integrators

The [baseline implementation](https://github.com/xuanx-ai/MoiraLoom/tree/7df62b35589be7d645465bef54f82fe7e409eedb) provides a Python package skeleton and a CLI entry point. This document describes the intended responsibilities and behavior of the framework. Module names, protocols, and deployment options are proposals. There is no stable SDK yet.

## 1. What the framework provides

MoiraLoom lets participants observe, decide, and act in a shared, evolving world. Humans and different kinds of agents can participate together. Environmental processes, social dynamics, and scheduled rules can advance the world even when no participant acts. Researchers can hold initial conditions constant, replace a controller or model, and compare outcomes across runs.

**The unit of execution is an independently advancing history of a world.** Each history has its own simulation clock, authoritative state, pending tasks, and ordered records. Each step answers four questions. Who can see what? Which changes are allowed? How are conflicts resolved? How can we trace the outcome?

| User | Supplies | Framework responsibilities |
|---|---|---|
| Application developer | Interaction design, identity provider, session experience | Create worlds, bind roles, advance time, manage subscriptions |
| Scenario author | Entities, relationships, initial conditions, action semantics, permissions, termination conditions | Load configuration, execute rules, maintain a common clock and commit order |
| Controller author | A policy that makes decisions from authorized observations | Deliver observations, schedule decisions, validate actions |
| Simulation model author | A model of environmental or population dynamics | Supply authorized inputs, coordinate time steps, resolve write conflicts |
| Experiment designer | Parameters, intervention points, metrics, comparison methods | Isolate runs, record versions and results, restore and branch |

An interactive application might keep one world running continuously. A batch experiment might run thousands of independent worlds unattended. Both use the same runtime and rules. The framework assumes no particular turn structure, victory condition, natural language interface, or model provider.

## 2. Component overview

```mermaid
flowchart TB
    subgraph Apps["Applications"]
        UI["Interactive client"]
        Lab["Experiment and evaluation tools"]
        Service["Third-party service"]
    end
    subgraph Host["Framework host"]
        API["World and session APIs"]
        Registry["Component registry and assembly"]
        Run["Run manager"]
    end
    subgraph Runtime["Runtime for one history"]
        Clock["Simulation clock and scheduler"]
        View["Projection and authorization"]
        Gate["Validation and conflict resolution"]
        Commit["Commit coordinator"]
        State["Authoritative state and pending tasks"]
        Coord["Model orchestration"]
    end
    subgraph Extensions["Replaceable components"]
        Rules["Scenario rules"]
        Agent["Human, scripted, and AI controllers"]
        Model["Environment and population models"]
    end
    subgraph Infra["Infrastructure adapters"]
        Store["Events, snapshots, and run manifests"]
        Output["Subscriptions, metrics, and traces"]
    end
    UI --> API
    Lab --> API
    Service --> API
    API --> Run
    Registry --> Run
    Run --> Clock
    Clock --> View
    API -->|External action| Gate
    State --> View
    View --> Agent
    Agent -->|Action| Gate
    Clock --> Coord
    State -->|Authorized inputs| Coord
    Coord --> Model
    Model -->|Proposed changes| Gate
    Gate <-->|Read-only validation and evaluation| Rules
    Gate --> Commit
    Commit --> State
    Commit --> Store
    Store -->|Restore| Run
    Commit -->|Authorized projections| Output
    Output --> API
```

Arrows show runtime data flow. The core defines the contracts it needs. Scenarios, controllers, simulation models, and storage adapters implement them. The host wires instances together. The core can operate without importing a specific scenario, UI, database, or model client. These logical components can initially share one Python process.

### Three distinct responsibilities

- **The host decides what runs.** It reads configuration, resolves component versions, allocates resources, and manages pause, resume, and shutdown. A process exiting and a world reaching its termination condition are separate events.
- **The runtime decides when work executes and in what order changes take effect.** It has exclusive write authority. All changes follow the same validation and commit path.
- **The scenario defines what changes mean.** It specifies domain objects, conservation constraints, action effects, and visibility policies. Assembly configuration or scenario adapters map domain fields so several scenarios can reuse a model.

## 3. Worlds, roles, and runs

| Object | Lifecycle and ownership |
|---|---|
| Scenario | A versioned template of rules and initial conditions that can instantiate many worlds |
| World | An instance with its own identity, initial conditions, entities, relationships, resources, and state |
| Branch | One history of a world with its own version, clock, queue, random streams, and component state |
| Run | An execution that advances a branch. A different process can resume it. Only one writer may commit to a branch at a time. |
| Entity | A referenceable domain object. It may be passive. The scenario determines which roles can operate on it. |
| Role | The subject of observation and action permissions. The scenario relates roles to entities. |
| Controller | The implementation currently deciding for a role. Replacing it preserves the role's identity, permissions, and world facts. |
| Session | A binding between an authenticated caller and an authorized world, branch, and role. Reconnection requires fresh authorization. |

**Separate state by purpose.** Authoritative state records facts. Observations expose selected facts to specific recipients. Private memories hold beliefs and their sources. Roles may disagree. Model variables, random stream positions, and the scheduler queue are execution state needed to continue a run. Metrics are derived data and can affect the world only through an explicit intervention or feedback rule.

The framework manages identity, versions, references, and time. Scenarios can define their own structured domain data. Cross-component exchanges must declare field schemas, units, and versions. A single entity-component system or graph database is optional.

## 4. Assembly and extension contracts

The host resolves the scenario, parameters, controller bindings, model dependencies, scheduling policy, and storage backend into a **run manifest**. It records resolved component identifiers and versions, configuration digests, initial random seeds, and time precision. Adapters read secrets from the execution environment. Secrets must stay out of the manifest.

| Proposed contract | Input → output | Constraint |
|---|---|---|
| WorldHost | Create, pause, advance, restore, or branch request → handles and status | Separate administrative permissions from role permissions |
| Scenario | Configuration → initial state, rules, roles, and schedule | Retain no mutable world reference after initialization |
| RuleSet | Read-only snapshot and trigger → rejection or candidate changes | Enforce domain rules without writing to storage or calling external services |
| ObservationPolicy | Audience, facts, and events → authorized fields and provenance | Withhold by default and apply one policy across output channels |
| Controller | Observations, private memory, decision opportunity → action or wait | May receive proactive decision opportunities. Cannot elevate privileges by claiming a role. |
| SimulationModel | Input slice, time interval, and model state → proposed changes and next model state | Declare read and write sets, step size, units, and dependencies |
| Store | Base version and commit batch → new version or conflict | Keep state, events, queue updates, and deduplication records consistent |
| Evaluator | Authorized event stream and manifest → metrics, explanations, comparisons | Read-only by default. Record metric definitions and versions. |

Before launch, check for missing role bindings, unavailable inputs, incompatible units, cycles without a same-step evaluation order, and concurrent writes without a merge policy. Report the component, field, and configuration path for each error. Start only after validation succeeds.

## 5. Advancing a history

```mermaid
sequenceDiagram
    participant H as Host
    participant T as Scheduler
    participant P as Controller or model
    participant R as Rules and resolution
    participant S as Commit and storage
    H->>T: Advance to a time or decision point
    T->>T: Select earliest due task and pin read version
    T->>P: Deliver authorized inputs and time interval
    P-->>R: Return action, wait, or proposed changes
    R->>R: Check permissions, version, constraints, and conflicts
    alt Accepted
        R->>S: Atomically write changes, events, and follow-up tasks
        S-->>T: Return new version and next scheduling point
        S-->>H: Send authorized receipts and subscription updates
    else Rejected or new decision required
        R-->>H: Return filtered reason and recovery options
    end
```

### Scheduling

The runtime owns simulation time. External latency counts as wall time. Only an explicit real-time policy maps it into world time. Offline runs can jump to the next event, interactive runs can pause for decisions, and continuous models can request an early stop at a time boundary.

At the same timestamp, order tasks by declared phase, priority, and stable sequence number. In sequential decisions, later roles can observe authorized results of earlier commits. In simultaneous decisions, a group reads one snapshot and the runtime resolves all proposals together. The scenario must select the semantics explicitly so network latency cannot decide the outcome.

When the queue is empty, distinguish waiting for external input, normal completion, and inability to progress. Apply a configurable diagnostic limit to loops that keep generating tasks at the same timestamp. Preserve the chain of triggers and report the problem without silently dropping events.

### Commits

Each proposal carries a unique request ID and a read context. The runtime binds its source, checks for duplicates, validates the version and permissions, then asks the rules for candidate changes, events, and follow-up tasks. One batch can contain many events and advances the state version once.

- For the same branch, authorized principal, request ID, and payload, return the existing receipt after checking current read permissions. Reject reuse of the ID with a different payload.
- A stale read can trigger rejection, recomputation, or a new decision under the applicable contract. Never silently change a role's commitment. Validate a simultaneous group as a unit to preserve its shared snapshot.
- If storage fails, publish no success notification. If delivery fails after commit, subscribers resume from a cursor and deduplicate by event ID. Dedicated adapters handle external effects. Replay must never trigger them again.

## 6. Multiple models and time scales

A controller decides what a participant intends to do. A simulation model computes how an environment or population changes under given conditions. Both can run together. The orchestrator coordinates sampling, variable exchange, time scales, and write conflicts without needing to understand domain equations.

Consider a regional resource network. Individuals adjust demand every minute, a regional model allocates supply hourly, and an environmental model updates the renewable resource limit daily. They share a timeline. Only the components due at a boundary need to run.

| Boundary | Inputs and computation | Commit and feedback |
|---|---|---|
| Minute | Collect individual requests accepted by the rules | Record increments with source and region |
| Hour | Aggregate demand over the preceding half-open interval and read the available limit | Commit allocations and the processing cursor together. Participants see their shares at the next observation. |
| Day | Compute regeneration from settled consumption and environmental parameters | Update the next day's limit and leave settled intervals unchanged |

At midnight, close the previous hour, settle the previous day, then open the new period. Sum increments over intervals, sample stocks at boundaries, and integrate rates over time. Field contracts must distinguish these quantities to prevent repeated counting of a stock as an increment.

Within a step, evaluate independent models first and pass results along dependency edges. A shared field needs a single writer or an explicit merge function. Prefer feedback on the next step. When same-step iteration is essential, the model combination must define convergence criteria, an iteration limit, and a failure policy. On failure, preserve the last consistent state and discard partial results.

## 7. Observations, identity, and isolation

The application authenticates users, the host validates sessions, the runtime enforces role permissions, and the scenario supplies domain visibility policies. External users, roles, controllers, and controlled entities have distinct identifiers. On controller handover, revoke the old binding and account for pending requests. Late proposals from the former controller cannot inherit the new binding's authority.

Project observations by selecting recipients, filtering fields, labeling sources, and producing independent copies. A message represents a sender's claim. A record of delivery establishes that the message was sent. The truth of its contents requires separate evidence. Apply visibility checks to model prompts, summaries, suggested actions, rejection reasons, and subscriptions.

Keep global versions internal. Give roles opaque observation tokens and audience-specific cursors. Two worlds differing only in hidden facts should expose identical visible fields and action hints to an unauthorized observer. If a hidden event causes a conflict, reveal only authorized explanations. These rules constrain logical data flow. Timing side channels remain possible.

In-process extensions are trusted. Before running untrusted code, isolate it in a process or container, pass only authorized data, and restrict files, networking, execution time, and memory. For external model timeouts or invalid proposals, the manifest selects a retry, wait, fallback controller, or pause policy. Record the actual outcome.

## 8. History, recovery, and experiments

Each commit should identify its world, branch, base version, simulation time, triggering task, proposal source, accepted changes, and ordered events. Keep internal recovery records separate from permission-filtered observation streams so ordinary subscribers do not need debugging privileges.

| Operation | Required data | Semantics |
|---|---|---|
| Restore | Latest snapshot and subsequent complete commits | Recover state, clock, pending tasks, model variables, memory, random stream positions, and deduplication records |
| Replay | Manifest, initial state, and recorded changes | Apply accepted results in order without invoking controllers, external models, or notification services |
| Branch | Complete execution state at a chosen version and a parent reference | Share immutable history and isolate subsequent writes, queues, memories, and random streams |
| Rerun | Fixed initial conditions, parameters, and component versions | Compute and decide again. External models can produce different results even with identical seeds. |
| Controlled experiment | Multiple manifests, intervention records, and common metrics | Declare controlled variables and replication counts. Distinguish an explanation of one trajectory from statistical evidence. |

Snapshots must identify the last applied commit. Recovery applies only later batches, without executing their original actions again. Older formats require a compatible reader or explicit migration. A model that cannot restore internal state must declare its limitations, such as supporting historical inspection without resumption at arbitrary points.

Experiment programs create runs, place checkpoints, and request interventions through the host. Interventions follow the commit path and record the operator, target, time, and change. Evaluators read authorized data only. To feed a metric back into the world, register the feedback as a model with explicit inputs and outputs.

## 9. Deployment and scaling

| Mode | Component placement | Use cases |
|---|---|---|
| Embedded Python | Host, runtime, and trusted extensions share a process and in-memory storage | Local debugging, rule validation, small experiments |
| Batch experiments | Workers run independent worlds or branches and share read-only definitions | Parameter sweeps, repeated sampling, policy comparisons |
| Long-running service | A session gateway connects to the run manager. The runtime uses persistent storage. | Multiple clients, reconnection, continuous operation |
| Isolated extensions | Controllers and expensive models run in separate workers and return versioned proposals | Heterogeneous dependencies, resource limits, untrusted extensions |

Parallelize independent worlds and branches first. Within a branch, workers may compute candidates concurrently from one snapshot. One logical writer resolves and commits the results. During a transfer of ownership across processes, storage must reject late writes from the previous owner. Consider partitioning a world and coordinating cross-partition consistency only after measurements identify commits as the bottleneck.

Monitor simulation progress, queue depth, decision latency, rejection and conflict counts, model execution time, snapshot size, and recovery time. A trace should link each commit to its trigger and component versions. Exclude private observation payloads, prompts, and secrets by default.

## 10. Validating the architecture

| Property | Test | Acceptance criterion |
|---|---|---|
| Domain independence | Load information diffusion and shared resource allocation scenarios | No core changes or domain-specific branches |
| Controller substitution | Hand one role to a script, a human, and a model in turn | Same visibility rights, action validity rules, and commit path |
| Observation isolation | Vary only hidden facts and compare actual controller inputs and errors | No hidden fields or global sequence numbers leak under equal permissions |
| Stable simultaneous resolution | Shuffle proposal arrival order within a group | Identical inputs, seeds, and resolution settings yield identical results |
| Component reuse | Use one environmental model in two scenarios, then replace its implementation | Only bindings and field mappings change. Controllers remain unchanged. |
| Correct time scales | Inject increments at boundaries and simulate failures before and after commits | Each increment belongs to one period. Totals agree after recovery. |
| Reliable history | Replay different snapshots to one commit, then fork two branches | Authoritative states agree and later writes stay isolated |
| Host substitution | Execute the same manifest through interactive and batch entry points | A fixed decision sequence produces identical domain events and final state |

### Implementation order and open decisions

First establish observable behavior for one world, covering timing, authorization, conflicts, and failure handling. Test the core boundary with a second independent scenario. Test extension contracts with alternative controller and model implementations. Then validate persistent recovery, model orchestration, and batch experiments. Before stabilizing a public SDK, verify that external authors can integrate components independently using the protocol documentation and compatibility tests.

Prototype decisions remain open for serialization formats, storage engines, remote extension protocols, and multiprocess scheduling. Evaluate them against cross-version recovery, commit consistency and throughput, transfer cost and isolation requirements, and parallel efficiency across independent worlds, respectively. These implementation choices should remain replaceable while the behavioral contracts hold.
