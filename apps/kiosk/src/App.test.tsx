import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { App } from "./App";
import { LangProvider } from "./i18n";
import { FakeMaster } from "./test/fakeMaster";

let master: FakeMaster;

beforeEach(() => {
  master = new FakeMaster();
  vi.stubGlobal("fetch", master.fetch);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderKiosk() {
  return render(
    <LangProvider initial="en">
      <App />
    </LangProvider>,
  );
}

async function startExam() {
  master.state = "checked_in";
  master.waveOpen = true;
  const user = userEvent.setup();
  renderKiosk();
  await user.click(await screen.findByRole("button", { name: "Start exam" }));
  await screen.findByRole("heading", { name: "Question 01" });
  return user;
}

describe("students sign in at any PC", () => {
  async function signIn(password: string) {
    const user = userEvent.setup();
    renderKiosk();
    await user.type(await screen.findByLabelText("Student ID"), "20240189");
    await user.type(screen.getByLabelText("Exam password"), password);
    await user.click(screen.getByRole("button", { name: "Sign in" }));
  }

  it("signs in with the ID and password, then waits for Start", async () => {
    await signIn("ABCD-EFGH");
    expect(await screen.findByRole("heading", { name: "Hello, سارة أحمد" })).toBeTruthy();
  });

  it("says when the ID and password don't match and clears the password", async () => {
    await signIn("WRONG");
    expect((await screen.findByRole("alert")).textContent).toContain("don't match");
    expect((screen.getByLabelText("Exam password") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Student ID") as HTMLInputElement).value).toBe("20240189");
  });

  it("explains a lockout", async () => {
    master.signInRefusal = "too_many_attempts";
    await signIn("ABCD-EFGH");
    expect((await screen.findByRole("alert")).textContent).toContain("Too many wrong tries");
  });

  it("clears the previous student's local copies when the PC is free again", async () => {
    window.localStorage.setItem("momtahan:answers:lab-101:2026001:x", "{}");
    window.localStorage.setItem("momtahan:lang", '"ar"');
    renderKiosk();
    await screen.findByLabelText("Student ID");
    expect(window.localStorage.getItem("momtahan:answers:lab-101:2026001:x")).toBeNull();
    expect(window.localStorage.getItem("momtahan:lang")).toBe('"ar"'); // the PC's own choice stays
  });

  it("asks to sign in again when this PC no longer holds the exam, then continues", async () => {
    master.state = "started";
    master.signInAgain = true;
    await signIn("ABCD-EFGH");
    expect(await screen.findByRole("heading", { name: "Question 01" })).toBeTruthy();
  });

  it("can't be sent empty", async () => {
    renderKiosk();
    await screen.findByLabelText("Student ID");
    const button = screen.getByRole("button", { name: "Sign in" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
  });
});

describe("waiting screens follow the master", () => {
  it("tells a PC that is not a seat to call the proctor", async () => {
    master.wrongSeat = true;
    renderKiosk();
    expect(await screen.findByText("This computer isn't one of this lab's PCs")).toBeTruthy();
  });

  it("says when this PC is waiting for approval, then continues on its own", async () => {
    master.pcState = "pc_pending";
    renderKiosk();
    expect(await screen.findByText("This PC is waiting for the proctor")).toBeTruthy();
    master.pcState = null;
    expect(
      await screen.findByRole("heading", { name: "Welcome" }, { timeout: 5_000 }),
    ).toBeTruthy();
  });

  it("says when this PC is out of service", async () => {
    master.pcState = "pc_out_of_service";
    renderKiosk();
    expect(await screen.findByText("This PC is out of service")).toBeTruthy();
  });

  it("shows the seat while idle", async () => {
    renderKiosk();
    expect(await screen.findByRole("heading", { name: "Welcome" })).toBeTruthy();
    expect(screen.getByText(/This is seat 7/)).toBeTruthy();
    expect(document.body.textContent).not.toContain("10.0.0.17");
  });

  it("waits for the wave, then offers Start", async () => {
    master.state = "checked_in";
    renderKiosk();
    expect(await screen.findByText(/has not opened yet/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Start exam" })).toBeNull();
    master.waveOpen = true;
    expect(
      await screen.findByRole("button", { name: "Start exam" }, { timeout: 5_000 }),
    ).toBeTruthy();
  });

  it("says when the master cannot be reached", async () => {
    master.offline = true;
    renderKiosk();
    expect(await screen.findByText("Cannot reach the lab master")).toBeTruthy();
  });
});

describe("writing the exam", () => {
  it("shows the HUD, the matrix and the first question", async () => {
    await startExam();
    expect(screen.getByRole("heading", { name: "CS101 Midterm" })).toBeTruthy();
    expect(screen.getByText("45:00")).toBeTruthy();
    const matrix = screen.getByRole("navigation", { name: "Question matrix" });
    expect(within(matrix).getAllByRole("button", { name: /^Question \d/ })).toHaveLength(3);
    expect(screen.getByText("0 of 3 answered")).toBeTruthy();
    // students don't need the PC's address or a per-chapter breakdown (owner's request)
    expect(document.body.textContent).not.toContain("10.0.0.17");
    expect(within(matrix).queryByText(/chapter/i)).toBeNull();
  });

  it("saves an answer chosen with the keyboard, with the next sequence number", async () => {
    const user = await startExam();
    const first = screen.getByRole("radio", { name: /The ALU/ });
    first.focus();
    await user.keyboard(" ");
    await waitFor(() => expect(master.saved).toHaveLength(1));
    expect(master.saved[0]).toMatchObject({
      questionId: "q1",
      seq: 1,
      answer: { type: "mcq", selected_option_ids: ["o1a1"] },
    });
    expect((await screen.findAllByText(/All answers saved ·/)).length).toBeGreaterThan(0);
    expect(screen.getByText("1 of 3 answered")).toBeTruthy();
  });

  it("fills word-bank blanks by clicking words, right to left for Arabic text", async () => {
    const user = await startExam();
    await user.click(screen.getByRole("button", { name: /^Question 3/ }));
    const blankOne = await screen.findByRole("button", { name: "Blank 1, empty" });
    expect(blankOne.closest("[dir]")?.getAttribute("dir")).toBe("rtl");
    await user.click(screen.getByRole("button", { name: "for" }));
    await user.click(screen.getByRole("button", { name: "x" }));
    await waitFor(() =>
      expect(master.saved.at(-1)?.answer).toEqual({
        type: "word_bank",
        blanks: { "1": "w1aa", "2": "w2bb" },
      }),
    );
    expect(screen.getByRole("button", { name: "for (used)" })).toHaveProperty("disabled", true);
    await user.click(screen.getByRole("button", { name: /Blank 1: for/ }));
    await waitFor(() =>
      expect(master.saved.at(-1)?.answer).toEqual({ type: "word_bank", blanks: { "2": "w2bb" } }),
    );
  });

  it("keeps answers on the PC while the master is away and sends them when it returns", async () => {
    const user = await startExam();
    master.offline = true;
    await user.click(screen.getByRole("button", { name: /^Question 2/ }));
    await user.click(screen.getByRole("radio", { name: "True" }));
    expect((await screen.findAllByText(/kept on this PC, retrying/)).length).toBeGreaterThan(0);
    const kept = Object.keys(window.localStorage).find(
      (k) => k.startsWith("momtahan:answers:") && !k.endsWith(":ui"),
    );
    expect(window.localStorage.getItem(kept ?? "")).toContain("true_false");
    master.offline = false;
    await waitFor(() => expect(master.saved).toHaveLength(1), { timeout: 5_000 });
    expect(master.saved[0]).toMatchObject({ questionId: "q2", answer: { value: true } });
  });

  it("reviews what is left and submits only on an explicit confirm", async () => {
    const user = await startExam();
    await user.click(screen.getByRole("button", { name: "Flag question 1 for review" }));
    await user.click(screen.getByRole("button", { name: "Review & finish exam" }));
    const dialog = screen.getByRole("dialog", { name: "Review before you finish" });
    expect(within(dialog).getByText("You answered 0 of 3 questions.")).toBeTruthy();
    expect(within(dialog).getAllByRole("button", { name: "Question 1" })).toHaveLength(2);
    expect(master.submitted).toBe(false);
    await user.click(within(dialog).getByRole("button", { name: "Finish and submit" }));
    expect(await screen.findByText("Your answers are submitted")).toBeTruthy();
    expect(master.submitted).toBe(true);
  });

  it("shows the locked screen when the master says the time is up", async () => {
    master.remainingMs = 0;
    await startExam();
    master.state = "locked_by_timeout";
    expect(await screen.findByText("Time is up", {}, { timeout: 5_000 })).toBeTruthy();
  });
});

describe("language", () => {
  it("switches the interface to Arabic, right to left", async () => {
    const user = userEvent.setup();
    renderKiosk();
    await screen.findByRole("heading", { name: "Welcome" });
    await user.click(screen.getByRole("button", { name: "عربي" }));
    expect(await screen.findByRole("heading", { name: "أهلًا بك" })).toBeTruthy();
    expect(document.documentElement.dir).toBe("rtl");
    expect(document.documentElement.lang).toBe("ar");
  });
});
