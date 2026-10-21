# Momtahan kiosk (student exam screen)

React + TypeScript + Vite. It is built into the lab master
(`apps/master/src/master/web/kiosk/`, not committed) and served by the master's **portal port**,
so a student PC only ever talks to its own lab master. Nothing is loaded from the internet.

The kiosk is a display. The master owns the timer and every lock; the kiosk shows the master's
remaining time and keeps unconfirmed answers on the PC (retrying) until the master confirms them.

## Build and test

From the repository root:

```bash
npm ci
npm run build    # design system, then the kiosk (type-check, bundle, offline + size check)
npm run check    # guard rails, type-check, unit and component tests (Vitest)
```

`scripts/check.sh` runs both.

## The API contract

`openapi.json` is the master's portal API. TypeScript types are generated from it at build time
(`src/api/schema.d.ts`, not committed). After changing the portal API in Python:

```bash
npm run api -w apps/kiosk   # re-export openapi.json and regenerate the types
```

A Python test fails while `openapi.json` is out of date.

## Layout

| Path | What |
|---|---|
| `src/App.tsx` | follows the master's state for this seat; waiting, done and time-up screens |
| `src/ExamScreen.tsx` | the exam: paper, autosave, countdown, navigation, review & submit |
| `src/state/answerQueue.ts` | autosave with sequence numbers, local copy, retry |
| `src/questions/` | one module per question type (registry) |
| `src/i18n.tsx` | every English and Arabic string |

## Development against a running master

```bash
npm run dev -w apps/kiosk    # proxies /api to KIOSK_MASTER (default http://127.0.0.1:18101)
```

The master knows a PC by its address, so the dev machine must be a seat in `lab.yaml`.
