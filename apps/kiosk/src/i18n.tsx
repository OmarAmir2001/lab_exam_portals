// Every string the student sees, in English and Arabic. The interface language is a per-PC
// choice; each question keeps its own direction (from the bank).
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import { readJson, writeJson } from "./state/storage";

const en = {
  brand: "Momtahan",
  skipLink: "Skip to content",
  offlineLab: "Offline lab network · {lab}",
  masterConnected: "Connected to the lab master",
  masterLost: "Connection lost",
  loading: "Connecting to the lab master…",

  // waiting screens
  idleTitle: "Welcome",
  idleBody: "This is seat {seat}. Sign in with your student ID and exam password.",
  signInId: "Student ID",
  signInPassword: "Exam password",
  signInPasswordHelp: "You were given it before the exam. No password? Ask the proctor.",
  signIn: "Sign in",
  signingIn: "Signing in…",
  signInWrong: "That student ID and password don't match. Check both and try again.",
  signInLocked: "Too many wrong tries. Wait a few minutes or ask the proctor to check you in.",
  signInElsewhere: "You are already signed in at another PC. Ask the proctor if you need to move.",
  signInSeatTaken: "Someone is already signed in at this PC. Use another PC.",
  signInWaveNotOpen: "Your exam isn't open yet. Wait for the proctor and try again.",
  signInFinished: "You have already finished this exam.",
  signInProblem: "The lab master refused the sign-in. Ask the proctor.",
  signInOffline: "Cannot reach the lab master. Try again in a moment.",
  signInAgainTitle: "Sign in again to continue",
  signInAgainBody:
    "This PC no longer holds your exam session. Sign in again with your ID and exam password: your answers and time are kept. No password? Ask the proctor to reconnect this PC.",
  wrongSeatTitle: "This computer isn't one of this lab's PCs",
  wrongSeatBody: "Tell the proctor. Use one of the lab's own PCs for the exam.",
  pcPendingTitle: "This PC is waiting for the proctor",
  pcPendingBody:
    "It hasn't been approved for exams yet. Ask the proctor to approve it on the Lab PCs page; this screen continues on its own.",
  pcOutOfServiceTitle: "This PC is out of service",
  pcOutOfServiceBody: "Please use another PC. The proctor can help.",
  offlineTitle: "Cannot reach the lab master",
  offlineBody: "Stay at your seat. This screen keeps trying and will continue on its own.",
  checkedInTitle: "Hello, {name}",
  waveClosedBody: "You are checked in. Your exam has not opened yet; wait for the proctor.",
  readyBody: "Your exam is open. Press Start when you are ready; the timer starts then.",
  needsCodeBody:
    "The lab master is waiting for the proctor to re-enter the wave code. Please wait.",
  start: "Start exam",
  starting: "Starting…",
  examFacts: "{subject} · {minutes} minutes · {questions} questions",
  rules: "Answers save as you go. You can change any answer until you finish or the time runs out.",
  submittedTitle: "Your answers are submitted",
  submittedBody:
    "You can leave your seat quietly. Thank you. This PC returns to the sign-in screen in a minute.",
  lockedTitle: "Time is up",
  lockedBody:
    "The exam closed at the deadline. Every answer saved before then is kept. This PC returns to the sign-in screen in a minute.",
  retryNow: "Try again now",

  // header / HUD
  studentId: "ID: {id}",
  seatLine: "Seat {seat} · {lab}",
  timeRemaining: "Time remaining",
  timerAmber: "{minutes} minutes left",
  timerCrimson: "Only {minutes} minutes left: check your answers.",
  savedAll: "All answers saved",
  savedAt: "All answers saved · {time}",
  saving: "Saving…",
  retrying: "Not saved yet: {count} kept on this PC, retrying",
  closed: "Saving closed",

  // matrix
  matrix: "Question matrix",
  progress: "{answered} of {total} answered",
  legendAnswered: "Answered ({count})",
  legendCurrent: "Current",
  legendFlagged: "Flagged ({count})",
  legendOpen: "Not answered ({count})",
  goTo: "Question {n}",
  cellAnswered: "answered",
  cellOpen: "not answered",
  cellFlagged: "flagged",
  connection: "This seat",
  connMaster: "Lab master",
  connSaving: "Saving",
  connSeat: "Seat",
  connLab: "Lab",
  connOk: "Connected",
  connLost: "Lost: retrying",
  connAllSaved: "All saved",
  connPending: "{count} waiting",
  language: "Interface language",

  // question
  questionBadge: "Question {n}",
  typeMcq: "Multiple choice",
  typeMcqMulti: "Multiple choice: choose all that apply",
  typeTrueFalse: "True or false",
  typeWordBank: "Word bank",
  chapter: "Chapter {chapter}",
  points: "{points} pts",
  point: "1 pt",
  picture: "Picture for this question",
  optionPicture: "Picture for option {letter}",
  true: "True",
  false: "False",
  mcqHelpSingle: "Choose one answer.",
  mcqHelpMulti: "Choose every correct answer.",
  tfHelp: "Choose True or False.",
  wbHelp: "Choose a blank, then a word from the bank. Choose a filled blank to empty it.",
  blankEmpty: "Blank {n}, empty",
  blankFilled: "Blank {n}: {word}. Press to empty it",
  fillHere: "Choose a word",
  bankTitle: "Word bank",
  bankHelp: "The word goes into the selected blank",
  wordUsed: "{word} (used)",
  blanksFilled: "{filled} of {total} blanks filled",
  clearBlanks: "Clear all blanks",
  placed: "{word} placed in blank {n}",
  cleared: "Blank {n} emptied",
  rejected: "The master refused an answer for question {n}. Choose it again or tell the proctor.",

  // previews
  upNext: "Next: question {n}",
  answered: "Answered",
  notAnswered: "Not answered",
  jumpTo: "Go to question {n}",

  // control bar
  flag: "Flag question {n} for review",
  unflag: "Remove the flag from question {n}",
  previous: "Previous",
  next: "Save & next",
  finish: "Review & finish exam",

  // review dialog
  reviewTitle: "Review before you finish",
  reviewSummary: "You answered {answered} of {total} questions.",
  reviewOpen: "Not answered",
  reviewFlagged: "Flagged for review",
  reviewNone: "None",
  reviewPending:
    "{count} answers are not saved on the master yet. Wait until they are saved before you finish.",
  reviewFinal: "After you finish you cannot change any answer.",
  backToExam: "Back to the exam",
  submit: "Finish and submit",
  submitting: "Submitting…",
  submitFailed: "Could not submit: the lab master did not answer. Try again.",
};

export type StringKey = keyof typeof en;
export type Lang = "en" | "ar";

const ar: Record<StringKey, string> = {
  brand: "ممتحن",
  skipLink: "تخطَّ إلى المحتوى",
  offlineLab: "شبكة المعمل دون إنترنت · {lab}",
  masterConnected: "متصل بخادم المعمل",
  masterLost: "انقطع الاتصال",
  loading: "جارٍ الاتصال بخادم المعمل…",

  idleTitle: "أهلًا بك",
  idleBody: "هذا المقعد رقم {seat}. سجّل الدخول برقمك الجامعي وكلمة مرور الامتحان.",
  signInId: "الرقم الجامعي",
  signInPassword: "كلمة مرور الامتحان",
  signInPasswordHelp: "حصلت عليها قبل الامتحان. ليست لديك كلمة مرور؟ اسأل المراقب.",
  signIn: "تسجيل الدخول",
  signingIn: "جارٍ تسجيل الدخول…",
  signInWrong: "الرقم الجامعي وكلمة المرور غير متطابقين. تحقق منهما وحاول مرة أخرى.",
  signInLocked: "محاولات خاطئة كثيرة. انتظر بضع دقائق أو اطلب من المراقب تسجيل حضورك.",
  signInElsewhere: "أنت مسجّل الدخول بالفعل على جهاز آخر. اسأل المراقب إن احتجت إلى الانتقال.",
  signInSeatTaken: "يوجد طالب مسجّل الدخول على هذا الجهاز. استخدم جهازًا آخر.",
  signInWaveNotOpen: "لم يُفتح امتحانك بعد. انتظر المراقب ثم حاول مرة أخرى.",
  signInFinished: "لقد أنهيت هذا الامتحان بالفعل.",
  signInProblem: "رفض خادم المعمل تسجيل الدخول. اسأل المراقب.",
  signInOffline: "تعذر الوصول إلى خادم المعمل. حاول بعد لحظة.",
  signInAgainTitle: "سجّل الدخول مرة أخرى للمتابعة",
  signInAgainBody:
    "لم يعد هذا الجهاز يحمل جلسة امتحانك. سجّل الدخول مرة أخرى برقمك الجامعي وكلمة مرور الامتحان: إجاباتك ووقتك محفوظة. ليست لديك كلمة مرور؟ اطلب من المراقب إعادة توصيل هذا الجهاز.",
  wrongSeatTitle: "هذا الجهاز ليس من أجهزة هذا المعمل",
  wrongSeatBody: "أخبر المراقب. استخدم أحد أجهزة المعمل للامتحان.",
  pcPendingTitle: "هذا الجهاز ينتظر موافقة المراقب",
  pcPendingBody:
    "لم تتم الموافقة عليه للامتحانات بعد. اطلب من المراقب الموافقة عليه في صفحة أجهزة المعمل؛ ستكمل هذه الشاشة تلقائيًا.",
  pcOutOfServiceTitle: "هذا الجهاز خارج الخدمة",
  pcOutOfServiceBody: "من فضلك استخدم جهازًا آخر. يمكن للمراقب مساعدتك.",
  offlineTitle: "تعذر الوصول إلى خادم المعمل",
  offlineBody: "ابقَ في مقعدك. تستمر هذه الشاشة في المحاولة وستكمل تلقائيًا.",
  checkedInTitle: "أهلًا {name}",
  waveClosedBody: "تم تسجيل حضورك. لم يُفتح امتحانك بعد؛ انتظر المراقب.",
  readyBody: "امتحانك مفتوح. اضغط «ابدأ» عندما تكون مستعدًا؛ يبدأ المؤقت عندها.",
  needsCodeBody: "خادم المعمل ينتظر أن يعيد المراقب إدخال رمز الدفعة. انتظر من فضلك.",
  start: "ابدأ الامتحان",
  starting: "جارٍ البدء…",
  examFacts: "{subject} · المدة بالدقائق: {minutes} · عدد الأسئلة: {questions}",
  rules: "تُحفظ إجاباتك أولًا بأول. يمكنك تغيير أي إجابة حتى تُنهي أو ينتهي الوقت.",
  submittedTitle: "تم تسليم إجاباتك",
  submittedBody:
    "يمكنك مغادرة مقعدك بهدوء. شكرًا لك. يعود هذا الجهاز إلى شاشة تسجيل الدخول خلال دقيقة.",
  lockedTitle: "انتهى الوقت",
  lockedBody:
    "أُغلق الامتحان عند الموعد النهائي. كل إجابة حُفظت قبل ذلك محفوظة. يعود هذا الجهاز إلى شاشة تسجيل الدخول خلال دقيقة.",
  retryNow: "حاول الآن",

  studentId: "الرقم: {id}",
  seatLine: "المقعد {seat} · {lab}",
  timeRemaining: "الوقت المتبقي",
  timerAmber: "الوقت المتبقي بالدقائق: {minutes}",
  timerCrimson: "الوقت المتبقي بالدقائق: {minutes} فقط. راجع إجاباتك.",
  savedAll: "كل الإجابات محفوظة",
  savedAt: "كل الإجابات محفوظة · {time}",
  saving: "جارٍ الحفظ…",
  retrying: "لم تُحفظ بعد: {count} محفوظة على هذا الجهاز، تتم إعادة المحاولة",
  closed: "أُغلق الحفظ",

  matrix: "خريطة الأسئلة",
  progress: "أجبت عن {answered} من {total}",
  legendAnswered: "مُجاب ({count})",
  legendCurrent: "الحالي",
  legendFlagged: "مُعلَّم ({count})",
  legendOpen: "دون إجابة ({count})",
  goTo: "السؤال {n}",
  cellAnswered: "مُجاب",
  cellOpen: "دون إجابة",
  cellFlagged: "مُعلَّم",
  connection: "هذا المقعد",
  connMaster: "خادم المعمل",
  connSaving: "الحفظ",
  connSeat: "المقعد",
  connLab: "المعمل",
  connOk: "متصل",
  connLost: "منقطع: إعادة المحاولة",
  connAllSaved: "الكل محفوظ",
  connPending: "{count} في الانتظار",
  language: "لغة الواجهة",

  questionBadge: "السؤال {n}",
  typeMcq: "اختيار من متعدد",
  typeMcqMulti: "اختيار من متعدد: اختر كل ما ينطبق",
  typeTrueFalse: "صح أو خطأ",
  typeWordBank: "بنك الكلمات",
  chapter: "الفصل {chapter}",
  points: "{points} درجات",
  point: "درجة واحدة",
  picture: "صورة لهذا السؤال",
  optionPicture: "صورة للاختيار {letter}",
  true: "صح",
  false: "خطأ",
  mcqHelpSingle: "اختر إجابة واحدة.",
  mcqHelpMulti: "اختر كل الإجابات الصحيحة.",
  tfHelp: "اختر صح أو خطأ.",
  wbHelp: "اختر فراغًا ثم كلمة من البنك. اختر فراغًا ممتلئًا لتفريغه.",
  blankEmpty: "الفراغ {n}، فارغ",
  blankFilled: "الفراغ {n}: {word}. اضغط لتفريغه",
  fillHere: "اختر كلمة",
  bankTitle: "بنك الكلمات",
  bankHelp: "توضع الكلمة في الفراغ المحدد",
  wordUsed: "{word} (مستخدمة)",
  blanksFilled: "امتلأ {filled} من {total} فراغات",
  clearBlanks: "تفريغ كل الفراغات",
  placed: "وُضعت {word} في الفراغ {n}",
  cleared: "تم تفريغ الفراغ {n}",
  rejected: "رفض الخادم إجابة السؤال {n}. اخترها مرة أخرى أو أخبر المراقب.",

  upNext: "التالي: السؤال {n}",
  answered: "مُجاب",
  notAnswered: "دون إجابة",
  jumpTo: "اذهب إلى السؤال {n}",

  flag: "علِّم السؤال {n} للمراجعة",
  unflag: "أزل العلامة عن السؤال {n}",
  previous: "السابق",
  next: "حفظ والتالي",
  finish: "مراجعة وإنهاء الامتحان",

  reviewTitle: "راجع قبل أن تُنهي",
  reviewSummary: "أجبت عن {answered} من {total} أسئلة.",
  reviewOpen: "دون إجابة",
  reviewFlagged: "مُعلَّمة للمراجعة",
  reviewNone: "لا يوجد",
  reviewPending: "{count} إجابات لم تُحفظ على الخادم بعد. انتظر حتى تُحفظ قبل أن تُنهي.",
  reviewFinal: "بعد الإنهاء لا يمكنك تغيير أي إجابة.",
  backToExam: "العودة إلى الامتحان",
  submit: "إنهاء وتسليم",
  submitting: "جارٍ التسليم…",
  submitFailed: "تعذر التسليم: لم يرد خادم المعمل. حاول مرة أخرى.",
};

/** Wall-clock time for "saved at", with Latin digits in both languages (like the timer). */
export function clockTime(date: Date, lang: Lang): string {
  return date.toLocaleTimeString(lang === "ar" ? "ar-EG-u-nu-latn" : "en-GB");
}

export const STRINGS: Record<Lang, Record<StringKey, string>> = { en, ar };

export type Translate = (key: StringKey, vars?: Record<string, string | number>) => string;

export function translate(lang: Lang, key: StringKey, vars?: Record<string, string | number>) {
  return STRINGS[lang][key].replace(/\{(\w+)\}/g, (match, name: string) =>
    vars && name in vars ? String(vars[name]) : match,
  );
}

interface LangContext {
  lang: Lang;
  setLang: (lang: Lang) => void;
  t: Translate;
}

const Context = createContext<LangContext | null>(null);
const LANG_KEY = "momtahan:lang";

export function LangProvider({ children, initial }: { children: ReactNode; initial?: Lang }) {
  const [lang, setLangState] = useState<Lang>(
    () => initial ?? (readJson<Lang>(LANG_KEY) === "ar" ? "ar" : "en"),
  );
  useEffect(() => {
    document.documentElement.lang = lang;
    document.documentElement.dir = lang === "ar" ? "rtl" : "ltr";
    document.title = translate(lang, "brand");
  }, [lang]);
  const setLang = useCallback((next: Lang) => {
    writeJson(LANG_KEY, next);
    setLangState(next);
  }, []);
  const value = useMemo<LangContext>(
    () => ({ lang, setLang, t: (key, vars) => translate(lang, key, vars) }),
    [lang, setLang],
  );
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

export function useLang(): LangContext {
  const value = useContext(Context);
  if (value === null) throw new Error("useLang outside LangProvider");
  return value;
}
