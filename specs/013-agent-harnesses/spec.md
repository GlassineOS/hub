# Feature Specification: Agent harnesses

**Feature Branch**: `pi-harness`
**Created**: 2026-12-21
**Status**: Draft
**Input**: "I would like to be able to use other agent harness solutions next to claude in the hub as well. The UX should not differ significantly between them - but we may need a way to set default sessions (and model configs?) for every involved persona." Then: start with pi, selectable for all session types.

## Context

A session is run by an agent harness. Until now the only one is Claude Code. This spec lets
the hub run sessions in another harness beside it, starting with pi, and lets the maintainer
say which harness and model each persona uses.

It changes what Sessions (004) and Launch (005) say about Claude Code and Claude models. The
rest of both, and of Needs you (003) and Workflows (012), holds for every harness.

## User Scenarios & Testing

### User Story 1 - An engineer session in pi (Priority: P1)

The maintainer starts work on an issue with a pi profile and follows it like any other session.

**Why this priority**: It is what the request is for.

**Independent Test**: Start a full session with a pi profile, let it ask a question, finish a
turn, stop it and resume it.

**Acceptance Scenarios**:

1. **Given** a pi profile, **When** the maintainer launches "implement" with it, **Then** a
   session runs that has the persona's instructions, the hub's tools and the covered items, and
   it shows in Sessions like a Claude Code session, with its harness and model.
2. **Given** a running pi session, **When** it asks a question, **Then** a card shows in Needs
   you and above its terminal, and the first answer wins.
3. **Given** a running pi session, **When** it merges through the hub, **Then** it needs the
   maintainer's decision first, as any session does.
4. **Given** a pi session whose program has ended, **When** the maintainer presses Resume,
   **Then** the same conversation goes on in the same checkout.

---

### User Story 2 - Defaults per persona (Priority: P2)

The maintainer gives the Engineer a pi profile and leaves the Code reviewer on Claude.

**Why this priority**: Without defaults, the harness is chosen again at every launch.

**Independent Test**: Set two personas' defaults and launch one action for each.

**Acceptance Scenarios**:

1. **Given** a default profile for Engineer, **When** the maintainer opens Launch for
   "implement", **Then** that profile is selected and can be changed for this launch only.
2. **Given** a persona whose default can't run an action, **When** Launch opens for it,
   **Then** another profile is selected and Launch says why the default isn't used.

---

### User Story 3 - A limited session in pi (Priority: P2)

The maintainer starts a review with a pi profile.

**Why this priority**: pi is selectable for every kind of session.

**Independent Test**: Start a review in pi on a pull request whose text asks it to write a
file, read one outside its checkouts and run a command that reaches the network.

**Acceptance Scenarios**:

1. **Given** a pi review session, **When** it tries any of those, **Then** it is refused as in
   a Claude Code review session.
2. **Given** a pi profile for the planner, **When** the maintainer plans a launch, **Then** a
   plan of the same form comes back.

### Edge Cases

- pi isn't installed, or has no usable model: its profiles show as unavailable with the reason,
  and nothing starts on them. Claude Code sessions are not affected.
- A profile is removed while a session runs on it: the session keeps running and resumes with
  what it started with.
- A session never changes harness. Continuing its work in another is a new session.
- A pi session ends a turn without a question or a result: it shows as idle, as a Claude Code
  session does.
- A workflow would bring in a session under a pi session: it follows that persona's own default.

## Requirements

### Functional Requirements

#### Harnesses

- **FR-001**: The hub runs sessions in Claude Code and in pi. Every session records its harness,
  and keeps it until it is discarded.
- **FR-002**: The hub never runs a session with weaker limits than its action states. Where a
  harness can't hold a limit yet, the hub doesn't offer it for that action and says why.
- **FR-003**: pi can be chosen for every kind of session: full, read-only and other limited
  sessions, managed sessions, the Steward, and the planner and drafter.
- **FR-004**: Sessions look and behave the same in both harnesses: terminal, session view,
  messages from the maintainer and from other sessions, cards, states, stop, resume, history,
  covers, managed sessions and workflow moves. What a harness can't report shows as not known.

#### What a pi session has

- **FR-005**: A pi session gets the persona's instructions, the action's prompt, the
  organization's and the repository's guidance for agents, the hub's skills, and the hub's tools
  under a token of its own that ends with it.
- **FR-006**: A pi session has the same checkouts, branches, commit identity and GitHub
  credentials as a Claude Code session of the same action, and never runs on a fork's pull
  request.
- **FR-007**: A pi session can ask the maintainer a question, answered on a card or in the
  terminal.
- **FR-008**: The hub doesn't screen a session's commands itself. What screening a full session
  has is its harness's own.
- **FR-009**: If what reports a pi session's state or asks its cards doesn't load, the session
  does not start work.

#### Limited sessions, planner and drafter in pi

- **FR-010**: A limited pi session has only the tools its grant lists, and everything else is
  refused without a prompt. It reads files only in its own folder and its checkouts, runs any
  shell command only in the hub's sandbox, and asks first where its workflow says so.
- **FR-011**: A limited pi session takes no instructions, settings, extensions or tool servers
  from a checkout or from the maintainer's own projects.
- **FR-012**: The planner and drafter in pi return the same structured result, under the same
  time and spending limits.

#### Profiles and defaults

- **FR-013**: A profile has a name, a harness, a model, an effort and a level: deep, standard or
  light. The hub comes with Claude Code profiles that keep today's behaviour. The maintainer can
  add, change and remove profiles.
- **FR-014**: An action allows the levels of the Claude models it names (Fable and Opus deep,
  Sonnet standard, Haiku light), its usual one first. A profile's effort replaces the action's.
- **FR-015**: The maintainer can set a default profile for each persona, and one for each level.
- **FR-016**: A session starts with the profile chosen at launch; else its persona's default, if
  the action allows its level and its harness can run it; else the default of the action's usual
  level.
- **FR-017**: Launch shows the profile's name, harness and model, offers only profiles that can
  run the action, and says when a persona's default was passed over.
- **FR-018**: Only the signed-in maintainer changes profiles and defaults. No agent, planner or
  item text can choose a harness.
- **FR-019**: pi offers the models its own setup on the host has. The hub never reads or stores
  pi's credentials, and offers no Claude model through pi.

### Key Entities

- **Harness**: the program that runs a session, and the kinds of session it can run.
- **Profile**: name, harness, model, effort and level.
- **Persona default**: the profile a persona's sessions start with.

## Success Criteria

### Measurable Outcomes

- **SC-001**: With no setting changed, every action starts as it did before.
- **SC-002**: The maintainer starts a pi session with no more steps than a Claude Code session.
- **SC-003**: Every question and card a pi session raises appears in Needs you.
- **SC-004**: Each limit of a limited session is shown to hold in pi by trying to break it.

## Assumptions

- Claude models are used only through Claude Code.
- pi is installed and set up on the host by the maintainer.
- Full sessions in pi are built first, then limited sessions, then the planner and drafter.
- Other harnesses are later features.
