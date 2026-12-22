import { useEffect, useState, type InputHTMLAttributes, type ReactNode } from "react";
import { Eye, EyeOff } from "lucide-react";
import { api, publicRead, setSession } from "../api";
import { APP_NAME, Logo } from "../brand";
import { loadPasswordCredential, storePasswordCredential } from "../credentials";
import { ThemeToggle } from "./ThemeToggle";

interface Props {
  onAuthed: () => void;
}

type Screen = "login" | "signup" | "verify" | "forgot" | "reset";

function onlyDigits(raw: string) {
  const map: Record<string, string> = {
    "۰": "0",
    "۱": "1",
    "۲": "2",
    "۳": "3",
    "۴": "4",
    "۵": "5",
    "۶": "6",
    "۷": "7",
    "۸": "8",
    "۹": "9",
    "٠": "0",
    "١": "1",
    "٢": "2",
    "٣": "3",
    "٤": "4",
    "٥": "5",
    "٦": "6",
    "٧": "7",
    "٨": "8",
    "٩": "9",
  };
  return raw
    .split("")
    .map((c) => map[c] ?? c)
    .join("")
    .replace(/\D/g, "")
    .slice(0, 6);
}

function clearAuthParams() {
  const url = new URL(window.location.href);
  if (!url.searchParams.has("auth") && !url.searchParams.has("token")) return;
  url.search = "";
  window.history.replaceState({}, "", url.pathname);
}

const inputClass =
  "w-full bg-surface-subtle border border-border text-ink rounded-xl py-3 px-3.5 outline-none focus:ring-2 focus:ring-accent/40 text-base [direction:ltr] text-left";

function PasswordInput(props: Omit<InputHTMLAttributes<HTMLInputElement>, "type" | "className">) {
  const [visible, setVisible] = useState(false);
  const Icon = visible ? EyeOff : Eye;
  return (
    <div className="relative">
      <input {...props} type={visible ? "text" : "password"} className={`${inputClass} pr-11`} />
      <button
        type="button"
        onClick={() => setVisible((v) => !v)}
        aria-label={visible ? "پنهان کردن رمز" : "نمایش رمز"}
        aria-pressed={visible}
        className="absolute inset-y-0 right-0 w-11 flex items-center justify-center text-ink-muted hover:text-ink-secondary rounded-s-xl"
      >
        <Icon size={18} aria-hidden="true" />
      </button>
    </div>
  );
}

function Field({ label, children, htmlFor }: { label: string; children: ReactNode; htmlFor?: string }) {
  if (htmlFor) return (
    <div className="space-y-1.5 text-start">
      <label htmlFor={htmlFor} className="block text-xs font-medium text-ink-muted">{label}</label>
      {children}
    </div>
  );
  return (
    <label className="block space-y-1.5 text-start">
      <span className="text-xs font-medium text-ink-muted">{label}</span>
      {children}
    </label>
  );
}

function Primary({ children, busy, disabled }: { children: ReactNode; busy?: boolean; disabled?: boolean }) {
  return (
    <button
      type="submit"
      disabled={busy || disabled}
      className="w-full min-h-[44px] py-3 bg-accent text-accent-ink hover:bg-accent-hover font-semibold rounded-xl text-sm disabled:opacity-50 transition-colors shadow-xs flex items-center justify-center"
    >
      {children}
    </button>
  );
}

function Ghost({ children, onClick }: { children: ReactNode; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="w-full min-h-[44px] text-center text-xs font-medium text-ink-secondary hover:text-ink transition-colors flex items-center justify-center"
    >
      {children}
    </button>
  );
}

function Brand({ subtitle }: { subtitle: string }) {
  return (
    <div className="text-center space-y-2">
      <h1 className="flex justify-center">
        <span className="wg-brand-plate inline-flex rounded-2xl px-3 py-2">
          <Logo height={40} alt={APP_NAME} className="max-w-full h-auto" />
        </span>
      </h1>
      <p className="text-sm text-ink-secondary">{subtitle}</p>
    </div>
  );
}

export function Login({ onAuthed }: Props) {
  const [screen, setScreen] = useState<Screen>("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [password2, setPassword2] = useState("");
  const [code, setCode] = useState("");
  const [linkToken, setLinkToken] = useState("");
  const [hint, setHint] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [emailChallenges, setEmailChallenges] = useState<boolean | null>(null);

  useEffect(() => {
    let cancelled = false;
    // Bounded, and retried on a fresh connection: a stalled check must not hold the screen.
    void publicRead<{ email_challenges_enabled?: boolean }>("/api/auth/capabilities/").then((data) => {
      if (!cancelled) setEmailChallenges(data?.email_challenges_enabled === true);
    });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    void loadPasswordCredential().then((cred) => {
      if (!cred) return;
      setEmail((cur) => cur || cred.email);
      setPassword((cur) => cur || cred.password);
    });
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const token = params.get("token") || "";
    const ident = params.get("identifier") || "";
    const auth = params.get("auth") || "";
    if (!ident || emailChallenges === null) return;
    if (!emailChallenges) {
      setError("این پیوند فعلاً قابل استفاده نیست. با رمز وارد شوید.");
      clearAuthParams();
      return;
    }
    setEmail(ident);
    setLinkToken(token);

    if (auth === "reset") {
      setScreen("reset");
      return;
    }
    if (auth === "change-email") {
      setError("اول وارد شوید، بعد پیوند تغییر ایمیل را دوباره باز کنید.");
      return;
    }
    if (auth === "verify" && token) {
      setBusy(true);
      api
        .verifyEmail(ident, undefined, token)
        .then((r) => {
          setSession(r);
          clearAuthParams();
          onAuthed();
        })
        .catch(() => {
          setScreen("verify");
          setError("این پیوند تأیید منقضی شده است. کد تازه را وارد کنید یا دوباره بفرستید.");
        })
        .finally(() => setBusy(false));
      return;
    }
    if ((auth === "magic" || (!auth && token)) && token) {
      setBusy(true);
      api
        .verify(ident, undefined, token)
        .then((r) => {
          setSession(r);
          clearAuthParams();
          onAuthed();
        })
        .catch(() => {
          setScreen("login");
          setError("این پیوند ورود منقضی شده است. با رمز وارد شوید.");
          clearAuthParams();
        })
        .finally(() => setBusy(false));
    }
  }, [onAuthed, emailChallenges]);

  const fail = (e: unknown) => setError(e instanceof Error ? e.message : "مشکلی پیش آمد. دوباره امتحان کنید.");

  const go = (next: Screen) => {
    setScreen(next);
    setError("");
    setHint("");
    setCode("");
  };

  const submitLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const r = await api.login(email.trim(), password);
      setSession(r);
      await storePasswordCredential(email.trim(), password);
      onAuthed();
    } catch (err) {
      const eobj = err as Error & { code?: string; status?: number };
      if (eobj.code === "email_not_verified") {
        try {
          const r = await api.resendVerification(email.trim());
          setHint(r.dev_code ? `کد آزمایشی: ${r.dev_code}` : "کد تأیید به ایمیلتان فرستاده شد.");
        } catch {
          setHint("کدی را که به ایمیلتان فرستادیم وارد کنید.");
        }
        setScreen("verify");
      }
      fail(err);
    } finally {
      setBusy(false);
    }
  };

  const submitSignup = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const r = await api.register(email.trim(), password, password2);
      if (r.access) {
        setSession({ ...r, access: r.access });
        await storePasswordCredential(email.trim(), password);
        onAuthed();
        return;
      }
      setHint(r.dev_code ? `کد آزمایشی: ${r.dev_code}` : "کد ۶ رقمی را در ایمیلتان ببینید.");
      setScreen("verify");
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
    }
  };

  const submitVerify = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const typed = onlyDigits(code);
      const r = await api.verifyEmail(email.trim(), typed || undefined, typed ? undefined : linkToken || undefined);
      setSession(r);
      await storePasswordCredential(email.trim(), password);
      clearAuthParams();
      onAuthed();
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
    }
  };

  const submitForgot = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const r = await api.forgotPassword(email.trim());
      setHint(r.dev_code ? `کد آزمایشی: ${r.dev_code}` : "اگر این حساب وجود داشته باشد، کد بازیابی فرستاده شد.");
      setPassword("");
      setPassword2("");
      setScreen("reset");
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
    }
  };

  const submitReset = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const r = await api.resetPassword({
        email: email.trim(),
        code: code.trim() || undefined,
        token: linkToken || undefined,
        password,
        password_confirm: password2,
      });
      setSession(r);
      await storePasswordCredential(email.trim(), password);
      clearAuthParams();
      onAuthed();
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div dir="rtl" className="min-h-dvh w-full overflow-x-hidden bg-canvas text-ink flex items-center justify-center p-4 pt-[max(1rem,env(safe-area-inset-top))] pb-[max(1rem,env(safe-area-inset-bottom))]">
      <div className="w-full max-w-[420px] mx-auto flex flex-col items-center justify-center">
        <div className="w-full flex justify-end mb-3"><ThemeToggle /></div>
        <div className="w-full bg-surface border border-border p-6 sm:p-8 rounded-3xl shadow-sm space-y-6">
          {screen === "login" && (
            <>
              <Brand subtitle="برای ادامه وارد شوید" />
              <form onSubmit={submitLogin} className="space-y-4" autoComplete="on">
                <Field label="ایمیل">
                  <input
                    id="login-email"
                    name="email"
                    type="email"
                    required
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    autoComplete="username"
                    className={inputClass}
                  />
                </Field>
                <Field label="رمز عبور" htmlFor="login-password">
                  <PasswordInput
                    id="login-password"
                    name="password"
                    required
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    autoComplete="current-password"
                  />
                </Field>
                {emailChallenges && <div className="flex justify-end -mt-2">
                  <button type="button" onClick={() => go("forgot")} className="text-[12px] text-ink-muted hover:text-ink-secondary">
                    رمز را فراموش کرده‌اید؟
                  </button>
                </div>}
                {error && <p className="text-danger text-xs">{error}</p>}
                <Primary busy={busy}>ورود</Primary>
              </form>
              <Ghost onClick={() => go("signup")}>
                حساب ندارید؟ <span className="text-ink-secondary">ثبت‌نام</span>
              </Ghost>
            </>
          )}

          {screen === "signup" && (
            <>
              <Brand subtitle="ساخت حساب تازه" />
              <form onSubmit={submitSignup} className="space-y-4" autoComplete="on">
                <Field label="ایمیل">
                  <input
                    id="signup-email"
                    name="email"
                    type="email"
                    required
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    autoComplete="username"
                    className={inputClass}
                  />
                </Field>
                <Field label="رمز عبور" htmlFor="signup-password">
                  <PasswordInput
                    id="signup-password"
                    name="password"
                    required
                    minLength={8}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    autoComplete="new-password"
                  />
                </Field>
                <Field label="تکرار رمز عبور" htmlFor="signup-password-confirm">
                  <PasswordInput
                    id="signup-password-confirm"
                    name="password_confirm"
                    required
                    minLength={8}
                    value={password2}
                    onChange={(e) => setPassword2(e.target.value)}
                    autoComplete="new-password"
                  />
                </Field>
                {error && <p className="text-danger text-xs">{error}</p>}
                <Primary busy={busy}>ساخت حساب</Primary>
              </form>
              <Ghost onClick={() => go("login")}>
                حساب دارید؟ <span className="text-ink-secondary">ورود</span>
              </Ghost>
            </>
          )}

          {screen === "verify" && (
            <>
              <Brand subtitle="تأیید ایمیل" />
              <form onSubmit={submitVerify} className="space-y-4">
                <p className="text-sm text-ink-muted text-center">
                  {hint || `کد ۶ رقمی فرستاده‌شده به ${email || "ایمیلتان"} را وارد کنید.`}
                </p>
                <Field label="کد تأیید">
                  <input
                    inputMode="numeric"
                    value={code}
                    onChange={(e) => setCode(onlyDigits(e.target.value))}
                    maxLength={6}
                    autoComplete="one-time-code"
                    className={`${inputClass} text-center tracking-[0.4em] font-mono text-lg`}
                  />
                </Field>
                {error && <p className="text-danger text-xs">{error}</p>}
                <Primary busy={busy} disabled={code.length < 6}>
                  تأیید و ورود
                </Primary>
              </form>
              <Ghost
                onClick={async () => {
                  setBusy(true);
                  setError("");
                  try {
                    const r = await api.resendVerification(email.trim());
                    if (r.already_verified) {
                      setHint("");
                      setError("ایمیل قبلاً تأیید شده است. وارد شوید.");
                      setScreen("login");
                      return;
                    }
                    setHint(r.dev_code ? `کد آزمایشی: ${r.dev_code}` : "کد تازه به ایمیلتان فرستاده شد.");
                  } catch (err) {
                    fail(err);
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                فرستادن دوبارهٔ کد
              </Ghost>
              <Ghost onClick={() => go("login")}>بازگشت به ورود</Ghost>
            </>
          )}

          {screen === "forgot" && (
            <>
              <Brand subtitle="بازیابی رمز عبور" />
              <form onSubmit={submitForgot} className="space-y-4">
                <p className="text-sm text-ink-muted text-center">Enter the email on your account. We’ll send a reset code.</p>
                <Field label="ایمیل">
                  <input
                    id="forgot-email"
                    name="email"
                    type="email"
                    required
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    autoComplete="username"
                    className={inputClass}
                  />
                </Field>
                {error && <p className="text-danger text-xs">{error}</p>}
                <Primary busy={busy}>فرستادن کد بازیابی</Primary>
              </form>
              <Ghost onClick={() => go("login")}>بازگشت به ورود</Ghost>
            </>
          )}

          {screen === "reset" && (
            <>
              <Brand subtitle="رمز تازه انتخاب کنید" />
              <form onSubmit={submitReset} className="space-y-4">
                {hint && <p className="text-sm text-ink-muted text-center">{hint}</p>}
                <Field label="کد بازیابی">
                  <input
                    inputMode="numeric"
                    value={code}
                    onChange={(e) => setCode(onlyDigits(e.target.value))}
                    maxLength={6}
                    autoComplete="one-time-code"
                    className={`${inputClass} text-center tracking-[0.4em] font-mono text-lg`}
                  />
                </Field>
                <Field label="رمز تازه" htmlFor="reset-password">
                  <PasswordInput
                    id="reset-password"
                    name="password"
                    required
                    minLength={8}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    autoComplete="new-password"
                  />
                </Field>
                <Field label="تکرار رمز تازه" htmlFor="reset-password-confirm">
                  <PasswordInput
                    id="reset-password-confirm"
                    name="password_confirm"
                    required
                    minLength={8}
                    value={password2}
                    onChange={(e) => setPassword2(e.target.value)}
                    autoComplete="new-password"
                  />
                </Field>
                {error && <p className="text-danger text-xs">{error}</p>}
                <Primary busy={busy}>ذخیرهٔ رمز و ورود</Primary>
              </form>
              <Ghost onClick={() => go("login")}>بازگشت به ورود</Ghost>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
