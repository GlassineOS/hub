# Feature Specification: Worktrees that clear themselves

**Feature Branch**: `storage`
**Created**: 2026-12-24
**Status**: Draft
**Input**: "History and cleanup is super cumbersome. Why can sessions not really be removed, and why is worktree management equally unusable? Why are they even separate concerns? Make linked sessions a detail of an otherwise generic worktree management. Add charts that help make informed decisions about cleanup, and a retention policy that actually matters and results in real cleanup. Let admins choose to keep certain important sessions and worktrees rather than making it intensely laborious to get rid of any."

## Context

Every task leaves a worktree, and most were never cleared: the hub listed only those it had made
itself, called work unfinished when its branch had been deleted after the merge, and asked for a
decision on each. This spec turns the default around. Worktrees go by themselves by rules the
maintainer sets once, what is only here is saved before it goes, and keeping something is the
exception that takes one press.

It replaces the history and cleanup of Sessions (004 FR-016 to FR-023, its User Story 1 and SC-001). A
past session is found, read and resumed from the worktree it belongs to.

## User Scenarios & Testing

### User Story 1 - Let it clear itself (Priority: P1)

The maintainer sets how long things stay, sees what that means now and in the coming month, and turns it on.

**Why this priority**: It is what ends the piling up. Anything done by hand comes back.

**Independent Test**: With worktrees of merged, open and unfinished work of different ages, turn the
rules on, and see exactly those go that the page said would go.

**Acceptance Scenarios**:

1. **Given** the rules are off, **When** the maintainer opens Worktrees, **Then** the page says how many would go and
   how much space that frees, and nothing has been removed.
2. **Given** the maintainer changes a rule, **When** it isn't saved yet, **Then** the numbers, the charts and the list
   already show what it would do.
3. **Given** a worktree whose pull request was merged and whose branch was deleted on GitHub, **When** its days have
   passed, **Then** it goes, because its work is in the pull request.

### User Story 2 - Keep what matters (Priority: P1)

The maintainer marks a worktree or a session as kept, and no rule touches it again.

**Independent Test**: Keep a worktree that would go next, let the rules run, and find it untouched.

**Acceptance Scenarios**:

1. **Given** a worktree that goes next, **When** the maintainer presses Keep on its row, **Then** it says "Kept" and
   leaves the ones that go.
2. **Given** a kept worktree, **When** the disk is over the size limit, **Then** it still stays.

### User Story 3 - Remove now, without fear (Priority: P2)

The maintainer removes one or many at once, whatever state they are in, and can put one back.

**Independent Test**: Remove a worktree with uncommitted changes and unpushed commits, put it back, and
find both as they were.

**Acceptance Scenarios**:

1. **Given** a worktree with work that is only here, **When** it is removed, **Then** that work is saved first, and
   "Put back" restores it at the same place.
2. **Given** an ended session, **When** the maintainer removes it and chooses to delete its conversation, **Then** it
   is in no list and no search any more.

### User Story 4 - Find and resume a session (Priority: P2)

The maintainer finds a past session by words said in it, in its worktree's row, and resumes it.

**Independent Test**: Search for words from a conversation, open the row it is in, and resume it.

### Edge Cases

- GitHub can't be asked: what depends on its answer stays, and says so.
- A program or a terminal is open inside a worktree: it is in use and stays.
- Files that can't be rebuilt are too large to save: the worktree stays until the maintainer decides.
- Saving fails halfway: nothing is removed.
- Something changes between the list and the removal: it is looked at again first, and stays if it no longer fits.

## Requirements

### Functional Requirements

**One list**

- **FR-001**: One page MUST list every worktree of the workspace's repositories, whoever made it, and every ended session.
  Worktrees of one task are one entry. A session with no worktree left is an entry of its own.
- **FR-002**: An entry MUST show its size, when it was last used, its repositories, branches and pull requests, what
  is only on this computer, its sessions, and what happens to it next and when, in words.
- **FR-003**: Work MUST count as on GitHub when a branch there has it or a pull request there ends at exactly that commit,
  also when the branch has since been deleted.
- **FR-004**: A session MUST be read, resumed and searched by the words in it from its entry. One that is running again MUST say so.
- **FR-005**: The list MUST be filtered by what happens to the entries, by when they were last used and by words, and ordered
  by size, use, name or what goes first.

**Charts**

- **FR-006**: The page MUST show how the disk is used, how much space sits in entries by when they were last used, and how the total
  has gone and would go over the next 30 days under the rules as they are set on the page. Each MUST say its numbers in
  words and as a table too.

**Rules**

- **FR-007**: The rules MUST set the days after which these go: finished pull requests, work on GitHub without a
  finished pull request, open pull requests, work that is only here, work with files too large to save, and ended sessions with
  no worktree. Each can be never, and the one with files too large to save is until the maintainer sets it, since those files are lost.
- **FR-008**: A size limit MUST be available: over it, the longest unused of what the rules may remove goes first.
- **FR-009**: The rules MUST be off until the maintainer turns them on, and MUST show what they would do, before
  they are saved, with the same numbers the removal then uses.
- **FR-010**: Never removed by the rules: what is kept, in use, used in the last 2 days, can't be judged, or
  holds something that can't be saved, such as another repository. Worktrees outside the work folder only when the maintainer includes them.
- **FR-011**: The rules MUST run by themselves several times a day, look at each entry again right before removing it, and
  leave a record of what went, when, why and what stayed.

**Keeping and removing**

- **FR-012**: Keep MUST be one press on an entry or on a selection, take effect at once, and be undone the same way.
- **FR-013**: The maintainer MUST be able to remove any entry that isn't kept, one or many at once. One in use needs its session to
  be stopped, which the confirmation says. Removing many at once MUST leave those in use.
- **FR-014**: Commits, uncommitted changes and files that are only here MUST be saved before a worktree goes, and be put back on
  request for 90 days. If they can't be saved, nothing is removed, unless the maintainer chose to delete them.
- **FR-015**: Deleting a conversation MUST be a choice of its own, say that it is for good, and delete the record and
  the transcript.
- **FR-016**: Only the maintainer, signed in, MUST be able to do any of this. No session can.

### Key Entities

- **Entry**: a task's worktrees with their sessions, or an ended session alone.
- **Rule**: how long one kind of entry stays after its work ended or it was last used.
- **Kept**: a mark by the maintainer that no rule passes.
- **Saved work**: what was only here, held for 90 days after its worktree went.

## Success Criteria

- **SC-001**: With the rules on, a finished task's worktree is gone within a week without anyone doing anything.
- **SC-002**: No commit or change is lost by a rule, and no file unless the maintainer set the rule for files too large to save.
- **SC-003**: From opening the page, clearing everything that is finished takes two presses.
- **SC-004**: Keeping an entry takes one press.

## Assumptions

- The workspace and the hub's own data are on one disk.
- Saved work stays on this computer and is not a backup.
