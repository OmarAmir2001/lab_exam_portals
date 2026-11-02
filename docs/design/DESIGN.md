---
name: Mission-Critical Academic Assessment
colors:
  surface: '#faf8ff'
  surface-dim: '#d2d9f4'
  surface-bright: '#faf8ff'
  surface-container-lowest: '#ffffff'
  surface-container-low: '#f2f3ff'
  surface-container: '#eaedff'
  surface-container-high: '#e2e7ff'
  surface-container-highest: '#dae2fd'
  on-surface: '#131b2e'
  on-surface-variant: '#444653'
  inverse-surface: '#283044'
  inverse-on-surface: '#eef0ff'
  outline: '#757684'
  outline-variant: '#c4c5d5'
  surface-tint: '#3755c3'
  primary: '#00288e'
  on-primary: '#ffffff'
  primary-container: '#1e40af'
  on-primary-container: '#a8b8ff'
  inverse-primary: '#b8c4ff'
  secondary: '#0051d5'
  on-secondary: '#ffffff'
  secondary-container: '#316bf3'
  on-secondary-container: '#fefcff'
  tertiary: '#003757'
  on-tertiary: '#ffffff'
  tertiary-container: '#004f7a'
  on-tertiary-container: '#77c2ff'
  error: '#ba1a1a'
  on-error: '#ffffff'
  error-container: '#ffdad6'
  on-error-container: '#93000a'
  primary-fixed: '#dde1ff'
  primary-fixed-dim: '#b8c4ff'
  on-primary-fixed: '#001453'
  on-primary-fixed-variant: '#173bab'
  secondary-fixed: '#dbe1ff'
  secondary-fixed-dim: '#b4c5ff'
  on-secondary-fixed: '#00174b'
  on-secondary-fixed-variant: '#003ea8'
  tertiary-fixed: '#cce5ff'
  tertiary-fixed-dim: '#93ccff'
  on-tertiary-fixed: '#001d31'
  on-tertiary-fixed-variant: '#004b73'
  background: '#faf8ff'
  on-background: '#131b2e'
  surface-variant: '#dae2fd'
typography:
  headline-xl:
    fontFamily: Geist
    fontSize: 32px
    fontWeight: '700'
    lineHeight: 40px
    letterSpacing: -0.02em
  headline-lg:
    fontFamily: Geist
    fontSize: 24px
    fontWeight: '600'
    lineHeight: 32px
    letterSpacing: -0.015em
  headline-md:
    fontFamily: Geist
    fontSize: 20px
    fontWeight: '600'
    lineHeight: 28px
    letterSpacing: -0.01em
  headline-sm:
    fontFamily: Geist
    fontSize: 16px
    fontWeight: '600'
    lineHeight: 24px
    letterSpacing: 0em
  body-lg:
    fontFamily: Inter
    fontSize: 18px
    fontWeight: '400'
    lineHeight: 28px
    letterSpacing: -0.005em
  body-md:
    fontFamily: Inter
    fontSize: 15px
    fontWeight: '400'
    lineHeight: 22px
    letterSpacing: 0em
  body-sm:
    fontFamily: Inter
    fontSize: 13px
    fontWeight: '400'
    lineHeight: 18px
    letterSpacing: 0.005em
  label-lg:
    fontFamily: IBM Plex Sans
    fontSize: 14px
    fontWeight: '600'
    lineHeight: 20px
    letterSpacing: 0.01em
  label-md:
    fontFamily: IBM Plex Sans
    fontSize: 12px
    fontWeight: '500'
    lineHeight: 16px
    letterSpacing: 0.02em
  label-sm:
    fontFamily: IBM Plex Sans
    fontSize: 11px
    fontWeight: '600'
    lineHeight: 14px
    letterSpacing: 0.04em
  timer-display:
    fontFamily: Geist
    fontSize: 28px
    fontWeight: '700'
    lineHeight: 32px
    letterSpacing: 0.05em
  code-dense:
    fontFamily: JetBrains Mono
    fontSize: 13px
    fontWeight: '500'
    lineHeight: 20px
    letterSpacing: 0em
rounded:
  sm: 0.125rem
  DEFAULT: 0.25rem
  md: 0.375rem
  lg: 0.5rem
  xl: 0.75rem
  full: 9999px
spacing:
  gutter: 1rem
  gutter-dense: 0.5rem
  margin: 1.5rem
  margin-kiosk: 1rem
  space-xs: 0.25rem
  space-sm: 0.5rem
  space-md: 0.75rem
  space-lg: 1.25rem
  space-xl: 2rem
---

## Brand & Style

The design system is engineered specifically for secure, distraction-free, high-stakes offline testing and university-scale examination administration. The target users encompass university proctors, lab administrators, IT invigilators, and examinees undergoing strict timed evaluations in locked-down hardware environments. 

The emotional signature must communicate unshakeable stability, rigorous academic neutrality, precision, and complete clarity under pressure. The interface strictly rejects decorative embellishments, unnecessary transitions, playful motifs, and unpredictable visual churn that could induce test anxiety or compromise readability.

The visual style is rooted in **Modern Enterprise Structuralism with High-Contrast Precision**:
- Rigid vertical alignment, unambiguous functional boundaries, and dense, scannable data layouts.
- Utilitarian hierarchy with crisp delineations between active workspace, navigation state, and critical telemetry (e.g., hardware lock status, local database sync state, secure offline caching).
- Systematic emphasis on high-contrast surfaces ensuring that examinees and invigilators can parse examination states, seating assignments, timer dynamics, and validation notifications instantly at a distance or under varied lab lighting conditions.

## Colors

The color palette is calibrated for rigorous optical ergonomics and compliance with WCAG AAA standards for critical text and actionable components. The design functions primarily in an institutional light mode to replicate standardized physical examination materials, with deliberate high-contrast tokens for indicators and controls.

### Functional Roles and Token Mappings

- **Primary (`#1e40af`) & Action Accent (`#2563eb`):** Anchors primary control sequences, active question indicators, confirmed answers, and verified administrative actions. It maintains a 7.2:1 contrast ratio against pure white and off-white background substrates.
- **Neutral Core (`#0f172a`):** Serves as the primary typographic ink and boundary anchor. Paired with structural slate tones (`#334155` for secondary text, `#64748b` for subtle metadata, `#cbd5e1` for borders, and `#f8fafc` for canvas surfaces).
- **Status Indicators (Universal Semantic Hierarchy):**
  - **Connected / Saved / Verified (`#047857` Emerald):** Represents safe local persistence, operational peer mesh, and answered items. Background container: `#ecfdf5`, border: `#a7f3d0`.
  - **Warning / Degraded / Syncing (`#b45309` Amber):** Denotes background batch uploads, low client-device battery, or flagged student activity. Background container: `#fffbeb`, border: `#fde68a`.
  - **Critical Alert / Timeout / Offline Drop (`#be123c` Rose/Crimson):** High-priority notification for locked browser violations, connection loss, expiring session windows, or invigilator overrides. Background container: `#fff1f2`, border: `#fecdd3`.

All interface colors must avoid relying solely on hue to communicate state; every status color is paired with a distinct shape, typographic label, or iconography.

## Typography

Typographic hierarchy within the design system prioritizes absolute legibility, vertical metric predictability, and cross-lingual equivalence. 

### Font Selection & Scripts
- **Primary Roman Structure:** Geist serves as the structural display typeface for titles and dense numerical readings (countdown timers, workstation IDs). Inter operates as the primary body reader to ensure maximum legibility for lengthy question stems and complex options. IBM Plex Sans provides structured, non-ambiguous rendering for micro-copy, status chips, and control labels.
- **Arabic Language System:** For right-to-left (RTL) localization across bi-lingual campuses, IBM Plex Sans Arabic seamlessly substitutes Geist and Inter without altering baseline alignment or vertical component footprints. It guarantees native diacritic rendering, clear character shaping for technical terminology, and distinct numeral forms (supporting both Eastern Arabic numerals `٠١٢٣٤٥٦٧٨٩` and Hindu-Arabic numerals `0123456789` via explicit configuration).
- **Tabular Figures:** All numeric rendering (countdown clocks, question indices, IP addresses, seat codes) must enforce open-type font features `tnum` (tabular numbers) and `zero` (slashed zeros) to prevent layout shifting during active exams.

## Layout & Spacing

The layout model is governed by an operational, fixed-boundary philosophy rather than standard consumer fluid dynamics. The UI is built to fit the strict boundaries of physical client displays (e.g., 1080p lab monitors, 16:10 laptops) without accidental horizontal overflow or unmanaged scroll states.

### Grid Foundations and Viewport Allocations
- **Examinee Kiosk Mode:** Operates on an anchor layout: a rigid top telemetry bar (48px fixed height), a dynamic three-column split consisting of the Question Navigator Palette (fixed 240px width), the primary Active Question Canvas (main viewport, constrained reading column maximum 768px for optimal ocular fatigue control), and an auxiliary Scratchpad/Reference Drawer (collapsible, 320px).
- **Proctor Lab Matrix:** Uses a high-density 12-column fluid grid scaling down to 16px gutters (`gutter-dense`), allowing a monitor grid of up to 48 workstation tiles simultaneously per 1080p display screen without nesting.
- **Responsive Handling:** When screen widths compress below 1024px (tablet proctoring mode), navigator panes tuck into persistent sliding off-canvas drawers activated by high-contrast structural toggles. The core exam question canvas maintains a fixed `margin-kiosk` of 1rem to prioritize dense display of code blocks, formulas, and multiple-choice options.

## Elevation & Depth

This design system avoids soft, floating neomorphic layers and diffused consumer dropshadows. Depth is articulated exclusively through **Tonal Layering and High-Contrast Structural Borders**. This ensures visual stability on lower-quality TN-panel laboratory monitors where low-opacity shadows become invisible or produce banded artifacts.

### Surface Architecture
- **Layer 0 (Canvas Base):** `#f8fafc` (Cool Slate). The global bedrock background of the application window.
- **Layer 1 (Resting Component Panels):** Pure `#ffffff`. Used for question cards, navigation strips, and workstation tiles. Anchored by a continuous, crisp 1px solid border (`#cbd5e1`).
- **Layer 2 (Elevated Active States & Overlays):** `#ffffff` with a high-definition boundary: a 1px solid `#94a3b8` outline accompanied by an immediate, low-diffusion tactical shadow (`0 2px 4px -1px rgba(15, 23, 42, 0.08)`). Reserved for dropdown option lists, modal verification dialogues, and floating timer notifications.
- **Layer 3 (Lockdown Modals & Emergency Overrides):** High-contrast scrim overlay (`rgba(15, 23, 42, 0.6)`) with foreground containers framed by a 2px prominent boundary in `#1e40af` (Administrative) or `#be123c` (Security/Session Interruption).

## Shapes

The design system implements a **Soft-Chiseled geometry (`roundedness: 1`)**. 

- Standard inputs, buttons, status badges, and answer selectable boxes utilize a strictly controlled `0.25rem` (4px) corner radius.
- Cards, workstation monitoring tiles, and primary dialog panels utilize `0.5rem` (8px, `rounded-lg`).
- Tabular item tags, question number indicators, and step badges maintain strict rectangularity (`0.25rem` or sharp `0px` where combined in segmented button groups).
- Pill shapes (`rounded-full`) are strictly reserved for live status indicators containing hardware state dots (e.g., active sync pulsing indicators) to contrast clearly against the rectangular academic content blocks.

## Components

### Buttons & Navigation Controls
- **Primary Action (Commit / Next / Submit):** Solid `#1e40af` background, `#ffffff` bold text, 4px radius, strictly 40px height for reliable touch and mouse click accuracy. Hover: `#1e3a8a`. Focus-visible: 2px solid white offset, surrounded by 2px solid `#2563eb`.
- **Secondary (Previous / Flag / Review):** Transparent surface with 1px border (`#cbd5e1`), `#0f172a` text. Hover: `#f1f5f9`.
- **Destructive / Urgent (Terminate Session / Lockout):** Solid `#be123c` background with white text, or 1.5px border `#be123c` on `#fff1f2` surface for alerts.

### Question Navigation Palette & Matrix
- Matrix of square buttons (36px × 36px) mapping all test items:
  - *Unvisited:* `#ffffff` surface, `#64748b` border, `#334155` text.
  - *Answered & Synced:* `#ecfdf5` surface, `#047857` solid border, `#065f46` bold text, featuring a subtle top-right check badge.
  - *Flagged for Review:* `#fffbeb` surface, `#b45309` border, with a corner indicator marker.
  - *Current Active:* Solid `#1e40af` surface, `#ffffff` text, framed with an outer 2px focus ring.

### Checkboxes & Multiple Choice Selectors (Question Items)
- **Selectable Option Cards:** Enclosed block cards spanning the full width of the question area. Resting: `#ffffff` surface, 1px `#e2e8f0` border. Hover: `#f8fafc` surface, `#94a3b8` border.
- **Selected State:** `#eff6ff` surface, 1.5px solid `#2563eb` border. The radio/checkbox indicator displays a high-contrast filled core in `#1e40af`.

### Workstation Seating Cards (Invigilator Dashboard)
- Compact, dense monitoring tiles configured in a laboratory matrix layout:
  - Header displays Workstation ID (e.g., `LAB-B-04`) and IP address in `code-dense` typography alongside candidate ID.
  - Central bar displays real-time exam progress (`38/50 answered`), candidate name, and active latency metrics.
  - Border encodes security status: Solid `#cbd5e1` for nominal operation, pulsing `#f59e0b` for unsynced buffer queues, and solid 2px `#e11d48` with a red warning banner for lockdown-browser violations or disconnected endpoints.

### Timers & System Monitors
- **Persistent Countdown Module:** Positioned consistently in the top-right quadrant. Employs `Geist` with tabular figures (`tnum`). 
  - Standard (Time remaining > 15m): Neutral slate background (`#0f172a`), `#ffffff` high-contrast digits.
  - Caution (Time remaining <= 15m): `#fffbeb` surface, `#b45309` border and digits.
  - Critical Final Countdown (Time remaining <= 5m): `#fff1f2` background, `#be123c` text, with persistent (non-flashing) visual urgency indicators.
- **Offline Sync Status Pill:** Persistent component displaying client storage state:
  - *All changes saved locally:* Green badge with solid dot indicator.
  - *Synchronizing to local lab master:* Amber badge with rotating sync indicator.
  - *Peer Mesh / Local Fallback Active:* High-visibility slate/indigo badge indicating secure local storage operation.