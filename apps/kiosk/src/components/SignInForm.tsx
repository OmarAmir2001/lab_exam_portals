// The idle screen's sign-in: the student types their ID and exam password at any free PC, and
// that PC becomes their seat. The master checks everything; this form only says what it answered.
import { useId, useState } from "react";
import type { FormEvent } from "react";
import { ApiError, api } from "../api/client";
import type { PortalStatus } from "../api/types";
import type { StringKey } from "../i18n";
import { useLang } from "../i18n";
import { Icon } from "./Icon";

const MESSAGES: Record<string, StringKey> = {
  wrong_credentials: "signInWrong",
  too_many_attempts: "signInLocked",
  already_signed_in: "signInElsewhere",
  seat_taken: "signInSeatTaken",
  wave_not_open: "signInWaveNotOpen",
  already_finished: "signInFinished",
};

export function SignInForm({ onSignedIn }: { onSignedIn: (status: PortalStatus) => void }) {
  const { t } = useLang();
  const ids = useId();
  const [studentId, setStudentId] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<StringKey | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      onSignedIn(await api.signIn(studentId.trim(), password));
    } catch (failure) {
      const key = failure instanceof ApiError ? MESSAGES[failure.signal] : undefined;
      setError(key ?? (failure instanceof ApiError ? "signInProblem" : "signInOffline"));
      setPassword("");
    } finally {
      setBusy(false);
    }
  }

  const errorId = `${ids}-error`;
  return (
    <form className="flex flex-col gap-md" onSubmit={(e) => void submit(e)} noValidate>
      <div className="field">
        <label className="label" htmlFor={`${ids}-id`}>
          {t("signInId")}
        </label>
        <input
          id={`${ids}-id`}
          className="input input-mono h-12 text-body-lg"
          value={studentId}
          onChange={(e) => setStudentId(e.target.value)}
          autoComplete="off"
          autoCapitalize="off"
          spellCheck={false}
          maxLength={32}
          required
          dir="ltr"
          aria-invalid={error === "signInWrong" || undefined}
          aria-describedby={error ? errorId : undefined}
        />
      </div>
      <div className="field">
        <label className="label" htmlFor={`${ids}-pw`}>
          {t("signInPassword")}
        </label>
        <input
          id={`${ids}-pw`}
          className="input h-12 text-body-lg"
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          autoComplete="off"
          maxLength={128}
          required
          dir="ltr"
          aria-invalid={error === "signInWrong" || undefined}
          aria-describedby={`${ids}-pw-help${error ? ` ${errorId}` : ""}`}
        />
        <p id={`${ids}-pw-help`} className="help">
          {t("signInPasswordHelp")}
        </p>
      </div>
      {error && (
        <p id={errorId} className="alert alert-danger" role="alert">
          <Icon name="error" className="size-5 shrink-0" />
          {t(error)}
        </p>
      )}
      <button
        type="submit"
        className="btn btn-primary h-12 self-start px-xl text-headline-sm"
        disabled={busy || studentId.trim() === "" || password === ""}
      >
        {t(busy ? "signingIn" : "signIn")}
      </button>
    </form>
  );
}
