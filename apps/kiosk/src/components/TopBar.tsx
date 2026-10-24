import { useLang } from "../i18n";
import { Icon } from "./Icon";

export function TopBar({ lab, online }: { lab: string | null; online: boolean }) {
  const { t } = useLang();
  return (
    <header className="app-header">
      <div className="mx-auto flex h-14 max-w-[1720px] items-center justify-between gap-md px-gutter">
        <div className="flex items-center gap-sm">
          <span className="flex size-9 items-center justify-center rounded-md bg-primary text-on-primary">
            <Icon name="shield" className="size-5" />
          </span>
          <div className="flex flex-col">
            <span className="font-headline text-headline-sm text-primary">{t("brand")}</span>
            {lab && (
              <span className="inline-flex items-center gap-xs text-label-sm text-on-surface-variant">
                <span className="size-2 rounded-full bg-secondary" aria-hidden="true" />
                {t("offlineLab", { lab })}
              </span>
            )}
          </div>
        </div>
        <span className={online ? "pill pill-ok" : "pill pill-danger"} role="status">
          {t(online ? "masterConnected" : "masterLost")}
        </span>
      </div>
    </header>
  );
}

export function LanguageToggle() {
  const { lang, setLang, t } = useLang();
  return (
    <div
      role="group"
      aria-label={t("language")}
      className="flex items-center rounded-sm bg-surface-high p-0.5"
    >
      {(["en", "ar"] as const).map((code) => (
        <button
          key={code}
          type="button"
          lang={code}
          aria-pressed={lang === code}
          onClick={() => setLang(code)}
          className={
            lang === code
              ? "rounded-xs bg-primary px-sm py-0.5 text-label-sm text-on-primary"
              : "cursor-pointer rounded-xs px-sm py-0.5 text-label-sm text-on-surface-variant hover:text-on-surface"
          }
        >
          {code === "en" ? "EN" : "عربي"}
        </button>
      ))}
    </div>
  );
}
