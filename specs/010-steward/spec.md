# Feature Specification: Steward

**Feature Branch**: `001-hub-app`
**Created**: 2026-11-06
**Status**: Draft
**Changed by**: [014](../014-work-home/spec.md), for the panel beside every view, which is a page of its own now. The rules about reading, writing and asking hold.
**Input**: "The Steward panel: the planning session beside every view, what it sees, and how the maintainer plans work with it."

## Context

- **Steward** is a side panel with a long-lived planning session that runs beside the
  maintainer, sees the view they are on and proposes work.

Depends on: App frame (001) for the phone sheet (App frame (001) FR-008), Building blocks
(002) for the Steward's badge (Building blocks (002) FR-013), Needs you (003) for what the
Steward asks, Sessions (004) for the compact session view and typed messages
(Sessions (004) FR-008), and Launch (005), since proposed work arrives as suggestions
that open Launch.

## User Scenarios & Testing

### User Story 1 - Plan new work from the current view (Priority: P2)

The maintainer asks the Steward to plan from what they are looking at.

**Given** the maintainer is on Work with two repositories selected and the Steward panel
open
**When** they press "＋ Plan new work with the Steward", add "start with the failing runs"
and send it
**Then** the SEES chips show Work and the two repositories, the Steward receives the view's
context and the words as the maintainer's message, and the panel keeps the width it had
after a reload.

### User Story 2 - A session says what needlessly stops it (Priority: P1)

An agent is refused something it should be able to do, and the Steward finds out why and gets it put right.

**Independent Test**: Let a session be refused a tool its task needs, and follow its report to the Steward.

**Acceptance Scenarios**:

1. **Given** a session is refused something its task needs, **When** it reports that, **Then** the Steward is woken with
   what was tried and what the hub answered, and the session gains no right by it.
2. **Given** the Steward can't settle it, **When** it needs the maintainer's word, **Then** it waits in Needs you, once.

### Edge Cases

- More than three repositories are selected: the SEES chips name none of them and show a
  count, and the Steward is told the same.
- The panel is dragged past its limits: it stops at 320 or 760 px (FR-001).
- On a phone the panel is a sheet (App frame (001) FR-008).

## Requirements

Each requirement is one testable statement. A requirement of another spec is cited with
the spec's name and number, as in "App frame (001) FR-011".

### Functional Requirements

- **FR-001**: The Steward is a side panel on the right that can be resized between 320
  and 760 px; the width is remembered per viewer.
- **FR-002**: The Steward panel is open by default on Overview, Roadmap, Work and Work
  item, and collapsed by default on Sessions, Knowledge and Notes.
- **FR-003**: The Steward shows the session in a compact session view with its model and
  a model select.
- **FR-004**: SEES chips show everything the Steward is told about the current view (the
  view, the selected repositories, the open item); it is told nothing the chips do not
  show.
- **FR-005**: Replaced by Work home (014) FR-005: what the Steward asks waits in Needs you, behind the one bell.
- **FR-006**: "＋ Plan new work with the Steward" sends the current view's context to
  the Steward as a request; the maintainer can add their own words (Sessions (004)
  FR-008).
- **FR-007**: The Steward can read the open work in one step: each open pull request by
  what it waits for (a person, a fix, its checks, or its author while a draft), the open
  issues, and the workflows failing on a default branch. What is one decision, such as
  the same dependency update in several repositories, is one entry, and whatever is left
  out is counted.
- **FR-008**: When it starts, the Steward names the items that need the maintainer and
  what each needs from them, most urgent first. It does not answer with counts alone.

- **FR-009**: Every session the hub starts can report what stops it needlessly: a permission, a tool, a workflow step, an
  instruction, its environment or a bug. A report says what it tried, what it was told, what it needs, and whether it
  holds the session up. Who reports, from which workflow and on which item comes from the hub's own record.
- **FR-010**: A report changes nothing by itself and gives no session a right. The session goes on with what it can.
- **FR-011**: A report wakes the Steward in the hub's words. The session's own words are read as data, with other open
  reports of the same kind and tool beside them.
- **FR-012**: The Steward can answer a report, file an issue for it, ask the Workflow author for a change, or put it to the
  maintainer. Filing an issue asks the maintainer first.
- **FR-013**: A Workflow author the Steward asks starts without the maintainer's yes, because it only drafts: only the
  maintainer saves a workflow (Workflows (012) FR-060). One runs at a time and three start in a day.
- **FR-014**: Closing a report tells the session that made it, and those whose report was closed as the same, what was decided.
- **FR-015**: A report that holds a session up and that no Steward is there to read is put to the maintainer after 15 minutes.
- **FR-016**: The maintainer sees every open report and what became of the others on the Steward's page, and can close one
  there. No page calls for attention about them, except the card of FR-012 or FR-015.

### Key Entities

- **Report**: what a session says stops it needlessly, where it stands (open, with the maintainer, with the Workflow author,
  closed), and what was decided.

- **Steward**: the planning session beside every view; it proposes work, which the
  maintainer launches.
- **View context**: what the Steward is told about the current view: the view, the
  selected repositories (up to three by name, else a count) and the open item.

## Success Criteria

No criteria of its own; App frame (001) SC-004 (keyboard-only pass) and App frame (001)
SC-003 (phone width) apply.

## Assumptions

- The Steward is a Claude Code session the hub runs, with its own persona.
- The hub runs on the maintainer's own machine and touches no device.

## Out of scope

- The Steward's persona and preset buttons (the persona library, Building blocks (002)).
