# Feature Specification: Work, its people and its goals on one page

**Feature Branch**: `hub-work-home`
**Created**: 2026-12-24
**Status**: Draft
**Input**: "A smart merge of Overview and Work, with a more direct and organic connection between entities and connected sessions and teams." Then, for the other pages: the same language for Workflows, an editor in the manner of Home Assistant with an agent beside it, collapsible threads of sessions, questions that carry explanations and previews, a reworked roadmap, and Knowledge and Notes as one page.

## Context

The hub grew a page per kind of thing: issues here, sessions there, notes elsewhere. To know how
a piece of work stands, the maintainer had to join them in their head. This spec turns that
around: the pages show pieces of work, goals, topics and workflows, and each shows who is on it.

The look and the behaviour come from the design boards "Work and sessions, merged" in the
organization's UI repository. Where a board and this spec differ, this spec holds and the board
is corrected.

It replaces the navigation and the phone layout of the app frame (001), the side panel of the
Steward (010 FR-001 to FR-003), the Overview and Roadmap pages (007), the Knowledge page (008) and
the Notes page (009), and the layout of the Workflows page (012). Their rules about what may be
read, written and asked hold unchanged.

## User Scenarios & Testing

### User Story 1 - See all work and who is on it (Priority: P1)

The maintainer opens the hub and sees every repository, how much waits for them, what is being worked on
and what nobody is on.

**Why this priority**: It is the question the hub is opened for.

**Independent Test**: With open items in several repositories and a few running sessions, open the
hub and say, without another click, how many things wait for you and who works on what.

**Acceptance Scenarios**:

1. **Given** a pull request that says it fixes an issue in another repository, **When** the
   maintainer opens Work, **Then** both stand in one piece of work with the sessions on either.
2. **Given** a session that asks something, **When** Work is open, **Then** the bell counts it,
   the window with it opens by itself, and the page behind it stays as it was.
3. **Given** a piece of work nobody is on, **When** the maintainer opens it, **Then** starting a
   session on it is one press away.

### User Story 2 - Follow a session as a conversation (Priority: P1)

**Why this priority**: A terminal is a poor place to read what an agent did and to answer it.

**Independent Test**: Open a running session, read what it did, send it a message, answer its
question, switch to its terminal and back.

**Acceptance Scenarios**:

1. **Given** a session that ran twenty commands, **When** its conversation is open, **Then** they
   are one line that opens, between what was said.
2. **Given** a session that started three others, **When** the maintainer looks at the sessions,
   **Then** the three stand under it, and folding them still shows who works and who waits.

### User Story 3 - Decide with the reasons in view (Priority: P1)

**Why this priority**: Two buttons don't carry a choice between approaches.

**Independent Test**: Let a session ask three questions, one with previews and one with several
answers, and answer them with a note.

**Acceptance Scenarios**:

1. **Given** choices with previews, **When** the maintainer looks at one, **Then** its preview
   shows beside the choices and nothing is sent.
2. **Given** several questions, **When** the maintainer has answered them, **Then** all answers
   are shown together before they are sent.

### User Story 4 - Know how far each goal is (Priority: P2)

**Independent Test**: Give a goal steps and signs that it is done, close the work of one step, and
see the goal move.

**Acceptance Scenarios**:

1. **Given** a goal whose steps are all done but whose signs aren't confirmed, **When** the roadmap
   is open, **Then** it asks for a look and doesn't call itself finished.
2. **Given** somebody changed the goal's issue meanwhile, **When** the maintainer saves its plan,
   **Then** nothing is overwritten and what was typed is still there.

### User Story 5 - Change a workflow with an agent beside you (Priority: P2)

**Independent Test**: Open a workflow, change a session's permissions by hand, ask the author for a
second change, undo one of the two and save.

### User Story 6 - Find what is known about a topic (Priority: P2)

**Independent Test**: Open a topic and see what the published docs say and what the private notes
say, and tell the two apart.

### Edge Cases

- GitHub or the host service can't be reached: the pages keep what was last read and say so.
- The project board on GitHub is empty: the roadmap shows the goals it finds in the strategy
  repositories' issues, says that they aren't on the board, and how to put them there.
- A session has no item, or its item is closed: it stands in the piece of the session that started
  it, or on its own.
- Two answers to one question, here and in the terminal: the first one counts.

## Requirements

### Functional Requirements

**The frame**

- **FR-001**: Every page MUST have the same bar with Work, Roadmap, Knowledge and Workflows, a bell with
  how many things wait for the maintainer, and a way to every other page. Old addresses MUST keep working.
- **FR-002**: The sessions MUST stand beside every page as threads: each under the one that started it,
  what waits first. A thread MUST fold, and a folded one MUST still say who works and who waits. The one
  being looked at MUST NOT be folded away by itself.
- **FR-003**: The Steward and the workflow author MUST have fixed places above the threads. The Steward
  MUST keep knowing which page the maintainer is on, or was on before opening it.
- **FR-004**: At phone width the page, the sessions and the Steward MUST be one press apart, and nothing
  may need sideways scrolling.
- **FR-005**: The bell MUST be the only thing that calls for the maintainer, and the only yellow one. It
  opens one window with everything that waits, which can be put away and opened again. A page MUST NOT
  repeat a request as a badge, a banner, a section or a card: it says at most, in plain words, that a
  session waits. No meaning may rest on colour alone.
- **FR-006**: What opens something MUST also close it, in the same place, and MUST NOT move under the
  pointer when it does.

**Work**

- **FR-007**: Open issues, pull requests and sessions MUST be joined into pieces of work across
  repositories: where a pull request says it fixes an issue, where pull requests name each other or share
  a branch name in different repositories, and where a session covers or holds them. Being part of the
  same goal MUST NOT join them.
- **FR-008**: The pieces MUST be grouped by how they stand: ready to merge, worked on, nobody on it. Items
  that nothing links MUST be reachable from the page and counted.
- **FR-009**: Every repository MUST show its open items and whether anyone works there. Choosing one MUST
  narrow the page.
- **FR-010**: A piece of work MUST show its items with their state, the sessions on each, the goals it is
  part of, and one session's conversation.
- **FR-011**: Every device MUST be shown with its last report in words, and MUST be reachable to ask it, show
  its screen and say what may be done with it. The hub MUST NOT claim to run tests on a device itself.

**A session's conversation**

- **FR-012**: A session MUST show as a conversation: what was said, with tool calls folded into one line that
  says what they were. Its terminal MUST stay one press away, with everything it offered.
- **FR-013**: The conversation MUST be readable by a login only. What the harness adds to a message MUST NOT
  be shown as if somebody said it.
- **FR-014**: An open question MUST be named in the conversation it belongs to, with a way to answer it. The
  message field says that the question comes first, and keeps what was typed.

**Questions**

- **FR-015**: A question MUST show every choice with its explanation, and its preview when it has one, in full.
  Previews MUST be comparable side by side.
- **FR-016**: Several questions MUST be answerable one by one with a way back, and shown together before they
  are sent. An own answer and a note MUST be possible for each.
- **FR-017**: A permission request MUST show exactly what would run. A merge, a device request and a move of a workflow MUST be
  asked in the same form, and MUST say what exactly is allowed and when it ends.
- **FR-018**: What the maintainer has begun to answer MUST survive a refresh of the list and closing the window.

**Goals**

- **FR-019**: The roadmap MUST show goals: why, the signs that it is done, and the steps with the work of each.
  A step's state MUST come from its work, and a goal MUST be finished only when its signs are confirmed.
- **FR-020**: A goal's plan MUST be kept as readable text in its issue, and the page MUST say so before it
  writes. A change MUST be refused when the issue changed since it was read, without losing what was typed.
- **FR-021**: Issues for steps MUST be filed only on the maintainer's press, with the repository named.

**Knowledge**

- **FR-022**: Published docs and private notes MUST be found from one place and shown together by topic. Each
  MUST always say which it is. Private notes MUST NOT appear in an address, a log or a session that can post.
- **FR-023**: A note's origin (seen, inferred, a guess, the maintainer's word, the archive) MUST be shown in plain
  words, and docs MUST NOT be given one they don't have.
- **FR-024**: The maintainer MUST be able to add, correct, retract and close notes, and MUST see what rests on a
  note before taking it away. No session may use these.

**Workflows**

- **FR-025**: The overview MUST show what can start work and where, and the running work at the step it is in.
- **FR-026**: A workflow MUST be editable as rows with all its settings and as text, and both MUST be the same
  definition. A change made in a row MUST leave the rest of the text as it was.
- **FR-027**: The workflow author MUST be beside the editor at all times without having to be opened. What it
  proposes MUST be marked in the rows, and kept or undone by the maintainer. Only the maintainer saves.
- **FR-028**: Settings that are fixed for the hub's own workflows MUST be shown as such, with the reason.

**Agents**

- **FR-030**: One page MUST show every agent: who it is, what it is told about itself, the workflows it carries out, what it
  runs on for each and whose choice that is, and who it is on GitHub.
- **FR-031**: What an agent runs on MUST be the hub's own answer for a session started now, and MUST say when the agent's own
  choice doesn't fit a workflow.
- **FR-032**: The maintainer MUST be able to choose the model for each kind of work and for each agent, and to add, change and
  remove the settings they choose from, on that page.
- **FR-033**: An agent's GitHub App MUST be created, installed and replaced from its entry, which says what its workflows need
  on GitHub and what it means to have none.

### Key Entities

- **Piece of work**: open items and sessions that belong together, across repositories.
- **Goal**: an issue with a reason, signs that it is done, and a plan of steps, each with its work.
- **Thread**: a session with the sessions it started.
- **Topic**: what the docs and the notes say about one subject.

## Success Criteria

- **SC-001**: From opening the hub, how much waits for the maintainer and who works on what can be told without another
  press, and the first request is one press away.
- **SC-002**: From any page, any running session's conversation is one press away.
- **SC-003**: Nothing that could be done on the replaced pages is lost.
- **SC-004**: Text has a contrast of at least 4.5:1 on paper and at night, and every page works with a keyboard.

## Assumptions

- The hub is used by one maintainer; there is no assignment of work between people.
- The boards show example sessions and tests; a real page shows only what exists.
- Out of scope: creating a new workflow. Who may run a workflow is fixed in the ones the hub ships with, so a
  new one needs a decision on that first. The page says so.
