# Momtahan user experience specification

How every Momtahan screen must behave for the people who use it. The visual system (colours, type,
components) is `notes/stitch_ui_design_interface/DESIGN.md`; this document is about **getting the
job done**: who does what, what each screen must show first, how errors, waiting and risky actions
work. A screen is finished when it meets this spec and the checks in §9 pass.

Sources: WCAG 2.2 AA (W3C); GOV.UK Design System patterns (question pages, error summary,
validation); Nielsen's heuristics (visibility of system status, error prevention, recognition over
recall); NN/g error-message guidelines; accessibility reports of exam platforms (Numbas, TAO);
lessons from last year's lab system (see `notes/OLD_SYSTEM_REVIEW.md`).

## 1. People and where they work

| Person | Where | When | What they need most |
|---|---|---|---|
| **Student** | Locked lab PC, Edge kiosk, keyboard + mouse, 1080p | 15–60 tense minutes | Sign in fast, read the question, answer, always know time left and that answers are saved |
| **Proctor** | Proctor station in the lab (same network as the master) | During waves; standing, glancing | Which wave is running, who is stuck, what to do next; no reading |
| **Doctor** | Office PC or laptop on the institute network, sometimes a phone | Weeks before; after for results | Upload questions, fix mistakes, approve a recipe, read marks |
| **Coordinator** | Office PC | Planning days, exam mornings | Plan exams, publish, hand out codes and passwords, see what is missing |
| **Lab IT** | Lab, admin PC | Setup days | Approve PCs, check the lab is ready |

Languages: students choose English or Arabic per PC (full RTL). Staff screens are English with
Arabic names and text shown correctly (`dir="auto"`, `<bdi>`).

## 2. Principles (each rule below is one of these)

1. **Task first.** Every screen opens on the thing this person must do next, in plain words, with
   one primary button. Reference information comes after.
2. **Status is always visible** (Nielsen #1): connection, saving, time, wave state, what a number
   means. Never a silent state.
3. **Prevent, then explain.** Disable what can't be done and say why; confirm what can't be undone;
   when something fails, say what happened and what to do next, in the user's words, without blame.
4. **One look, one meaning.** The same thing looks and is named the same everywhere (a wave state
   badge, a "Published" chip, a primary button). Colour never carries meaning alone.
5. **Progressive disclosure.** Rare, advanced or dangerous actions are folded (`<details>`) or on
   their own page, never laid out at the same weight as the main action.
6. **Calm under pressure.** No decoration, no motion except progress, no emoji, no marketing copy.
   Urgency through words and contrast, never flashing.

## 3. Navigation and page structure

- **App bar** (every staff page): product name, the user's sections, who is signed in, sign out.
  The current section is marked by **colour and an underline, never by a change of size**: the bar
  must not move when you change section.
- **Page header**: breadcrumb when deeper than one level, the page title (what this page is about,
  e.g. the exam's title), and at most one primary action plus one secondary action.
- **Order of content**: (1) what needs attention / the next step, (2) the main work area, (3)
  supporting information, (4) folded advanced and dangerous actions.
- **Widths**: main work column ≥ 60% on desktop; at 390 px everything stacks, nothing scrolls
  sideways except a data table inside its own scroll area.

## 4. Text

- Sentence case everywhere; verbs on buttons ("Publish to the labs", not "Submit").
- Name things the way the person does: "wave", "PC", "seat", "exam password", "wave code". Never
  internal words on screen (package ID, sha, signal codes, "pool", "outbox") unless the screen is
  for IT, and then with a label.
- **Monospace only for things typed or compared character by character**: student IDs, exam IDs,
  wave codes, passwords, file names, fingerprints. Times, dates, counts and labels use the normal
  fonts with tabular figures.
- Smallest text: 12 px (DESIGN.md's 11 px `label-sm` is raised to 12 px for lab monitors read at a
  distance). Uppercase only for short eyebrow labels.
- Times are local (the institute's time zone), with the day when it isn't today.

## 5. States every data view designs

| State | Must show |
|---|---|
| Loading / slow | What is happening ("Checking the plan and fetching rosters…") on the button that started it, which is disabled |
| Empty | Why it is empty and the first thing to do, with the button or link to do it |
| Error | What went wrong, in human words, next to where it happened, plus the way forward |
| Partial | What is missing and why ("2 waves have no results yet") |
| Success | What changed and what to do next ("Published. Each lab downloads it on its next sync.") |

## 6. Forms and errors

- Every field has a visible label; hints under the label; required by default, optional marked
  "(optional)".
- Server validation is the authority. Errors are shown **twice**: a summary at the top of the form
  listing each problem, and a message next to the field (GOV.UK error summary + error message).
  The summary receives focus. Never "invalid"/"valid": say how to fix it.
- Submit buttons disable while their request runs and show a busy label.
- Uploads: say accepted types and size; after upload show a report (counts, then row-by-row
  problems) before anything is saved.

## 7. Risky actions

| Kind | Pattern |
|---|---|
| Reversible (e.g. archive, take a PC out of service) | One click + success message with the way back |
| Sensitive (wave codes, passwords, publish, enrol/revoke a lab) | Password re-check (already in place), then the action; logged, and the screen says so |
| Destructive (delete, remove a lab with history, purge results) | Folded behind "Remove…", explains consequences in numbers, requires a confirming tick or typing the ID; the button is red and names the action |

Never put a destructive button next to a primary button at the same size.

## 8. Screen requirements

### Student (kiosk)
- **Sign-in**: ID and exam password only; generic error for wrong ID/password; lockout message
  says to wait or ask the proctor. The seat number is visible (proctors check it).
- **Ready**: exam title, subject, duration, **number of questions**, the rules in two lines, one
  "Start exam" button; the timer starts on Start and the screen says so.
- **Exam**: the question is the biggest thing on screen; time left always visible (amber at 15
  minutes left or a third of the exam, red at 5 minutes or a sixth, whichever is less, so a short
  exam isn't amber from the start; never flashing; announced to screen readers once at each step
  with the minutes left, not every second);
  save state always visible; answered count visible; navigator with answered / unanswered / flagged
  shown by shape or text as well as colour; "Finish" opens a review listing unanswered and flagged
  questions and lets the student submit anyway.
- **Problems**: connection loss says answers are kept on this PC and are being retried; time up and
  submitted are calm end screens that say the PC returns to sign-in.
- Arabic: whole interface mirrors; each question keeps its own direction.

### Proctor (lab master)
- Opens on **the open wave** (else the next one), with a one-line state ("Wave 1 · open · 12
  writing · 3 not here yet") and the single next action (enter code / close wave / seal results).
- **Seat grid** is the main area: PC number large; student name; state in words + colour; time left;
  answered count; problems (locked, offline) stand out. IP addresses only on the Lab PCs page.
- Check-in, move seat and add-at-desk are secondary (folded under the grid's side panel).
- Events read as sentences ("Ahmed Ali signed in at PC-03"), newest first, the last 10 with "show
  more".
- Waves grouped by day; today first; past days folded.

### Doctor
- **Home**: a "Needs your attention" list first (uploads waiting for review, recipes in draft,
  results arrived), then subjects.
- **Subject**: next step first (review the pending upload / approve the recipe), then the bank
  summary; upload steps numbered; template download one click with the types pre-ticked.
- **Upload report**: counts first (accepted / with problems / warnings), then problems grouped by
  row, then "Approve N questions" as the one primary action.
- **Results**: per exam, the roster check (missing waves) first, then marks; CSV download.

### Coordinator
- **Overview**: "Needs attention" (exams built but not published, labs not enrolled or not
  reporting PCs, plans with problems, waves without results) and **"Today and upcoming"** (exams
  with time and labs), then activity.
- **Exam page**: a status strip with the exam's stage (Draft → Built → Published → Results) and the
  next step as the primary action; labs and rosters as the main area; wave codes and passwords as
  clearly logged actions; *Run again* and *Remove or archive* folded.
- **Exam engine**: upload → check → create; counts first; rows with problems first.
- **Labs / People / Subjects**: list with status; add form; risky actions folded per row.

## 9. Checks before a screen is done

1. Screenshots at 1440×900 and 390×844 in English, and in Arabic for the kiosk: no sideways page
   scroll, nothing clipped, the next step visible without scrolling at 1440.
2. Keyboard only: every action reachable in a sensible order, focus always visible, no trap.
3. Automated accessibility scan (axe-core) with no serious or critical violations.
4. Contrast: text ≥ 4.5:1 (≥ 7:1 for exam text and timer), non-text ≥ 3:1.
5. Every state in §5 seen once (empty, error, slow) for each new data view.
6. Words: no internal jargon, no "invalid", buttons are verbs, times are local.
