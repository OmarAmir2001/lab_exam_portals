import { Countdown, formatClock, toneFor } from "./countdown";

describe("countdown", () => {
  it("formats minutes and hours and never shows negative time", () => {
    expect(formatClock(14 * 60_000 + 29_000)).toBe("14:29");
    expect(formatClock(65 * 60_000)).toBe("1:05:00");
    expect(formatClock(400)).toBe("00:01"); // rounds up: 00:00 means really over
    expect(formatClock(-5_000)).toBe("00:00");
  });

  it("turns amber at 15 minutes and crimson at 5", () => {
    expect(toneFor(15 * 60_000 + 1)).toBe("calm");
    expect(toneFor(15 * 60_000)).toBe("amber");
    expect(toneFor(5 * 60_000 + 1)).toBe("amber");
    expect(toneFor(5 * 60_000)).toBe("crimson");
  });

  it("counts down from the master's last word and re-anchors", () => {
    let now = 1_000;
    const clock = new Countdown(() => now);
    clock.anchor(60_000);
    now += 10_000;
    expect(clock.remainingMs()).toBe(50_000);
    clock.anchor(55_000); // the master says more is left (e.g. PC was slow): believe the master
    expect(clock.remainingMs()).toBe(55_000);
    now += 120_000;
    expect(clock.remainingMs()).toBe(0);
  });
});
