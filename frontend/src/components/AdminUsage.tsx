import { useEffect, useState } from "react";
import { api, type UsageUser } from "../api";
import { formatInstant } from "../timezone";

interface Props {
  onClose: () => void;
}

function usageValue(value: number | string | null | undefined, unknown?: number) {
  if (value == null) return "نامشخص";
  const formatted = Number.isFinite(Number(value)) ? new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 3 }).format(Number(value)) : String(value);
  return unknown ? `${formatted} (جمع موارد مشخص؛ ${new Intl.NumberFormat("fa-IR").format(unknown)} نامشخص)` : formatted;
}

export function AdminUsage({ onClose }: Props) {
  const [users, setUsers] = useState<UsageUser[]>([]);
  const [plans, setPlans] = useState<{ slug: string; name: string; is_active: boolean }[]>([]);
  const [month, setMonth] = useState("");
  const [quota, setQuota] = useState<{ at: string; source: string } | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  const load = async () => {
    const r = await api.adminUsage();
    setUsers(r.users);
    setPlans(r.plans);
    setMonth(r.month_start);
    setQuota(r.ai_quota ?? null);
  };

  useEffect(() => {
    load().catch((e) => setErr(e instanceof Error ? e.message : "خطا"));
  }, []);

  const patch = async (id: number, body: Record<string, unknown>) => {
    setBusy(true);
    setErr("");
    try {
      await api.adminPatchUser(id, body);
      await load();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "خطا");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/70 flex items-end justify-center pt-[env(safe-area-inset-top)]" onClick={onClose}>
      <div
        className="w-full max-w-[480px] h-[92vh] overflow-y-auto bg-surface rounded-t-3xl p-5 space-y-3"
        dir="rtl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex justify-between items-center">
          <h3 className="font-bold">مصرف کاربران</h3>
          <button onClick={onClose} className="text-xs text-ink-muted">
            بستن
          </button>
        </div>
        <p className="text-[11px] text-ink-muted">از ابتدای ماه {month}. طرح‌ها الان دستی‌اند؛ سبد خرید بعداً.</p>
        {quota && (
          <div role="alert" className="rounded-xl border border-danger/40 bg-danger-soft p-3 text-xs text-danger" data-testid="ai-quota-banner">
            <p className="font-bold">اعتبار OpenAI تمام شده است</p>
            <p className="mt-1">دستیار، گفتگوی صوتی و دیکته برای همه کار نمی‌کنند. حساب OpenAI را شارژ کنید؛ با اولین درخواست موفق این پیام خودش می‌رود.</p>
            <p className="mt-1 text-ink-muted">آخرین خطا: {formatInstant(quota.at)}</p>
          </div>
        )}
        {err && <p className="text-xs text-danger font-bold">{err}</p>}
        {users.map((u) => (
          <div key={u.id} className="border border-border rounded-2xl p-3 space-y-2 text-xs">
            <div className="flex justify-between gap-2">
              <span className="font-mono text-left truncate" dir="ltr">
                {u.email || `#${u.id}`}
              </span>
              <span className={u.is_active ? "text-success" : "text-danger"}>{u.is_active ? "فعال" : "قطع"}</span>
            </div>
            <p className="text-ink-muted">
              کارت {u.items} · درخواست {u.requests_month} · هوش {u.ai_month}
              {u.email_verified ? "" : " · ایمیل تأیید نشده"}
              {u.is_staff ? " · مدیر" : ""}
            </p>
            {u.ai_breakdown_month && <div className="space-y-2 border-t border-border pt-2">
              <p className="font-bold">جزئیات مصرف هوش مصنوعی در این ماه</p>
              {u.ai_breakdown_month.length === 0 && <p className="text-ink-muted">رویدادی ثبت نشده است.</p>}
              {u.ai_breakdown_month.map((row) => <div key={`${row.provider}:${row.service}:${row.model}`} className="rounded-lg bg-surface-subtle p-2 leading-6">
                <p dir="ltr" className="break-all text-left">{row.provider} · {row.service} · {row.model}</p>
                <p>درخواست: {usageValue(row.requests)} · توکن ورودی: {usageValue(row.input_tokens, row.input_tokens_unknown_requests)} · خروجی: {usageValue(row.output_tokens, row.output_tokens_unknown_requests)} · تفکر: {usageValue(row.reasoning_tokens, row.reasoning_tokens_unknown_requests)}</p>
                <p>خواندن از حافظه: {usageValue(row.cached_input_tokens, row.cached_input_tokens_unknown_requests)} · نوشتن در حافظه: {usageValue(row.cache_write_tokens, row.cache_write_tokens_unknown_requests)} · زمان صوت: {usageValue(row.duration_seconds, row.duration_seconds_unknown_requests)} ثانیه · زمان درخواست: {usageValue(row.call_duration_ms, row.call_duration_ms_unknown_requests)} میلی‌ثانیه</p>
                <p>هزینهٔ ثبت‌شده: {usageValue(row.cost_microusd, row.cost_microusd_unknown_requests)} میکرودلار · بدون قیمت: {usageValue(row.unpriced_requests)} · مصرف تأییدنشده: {usageValue(row.unconfirmed_requests)}</p>
              </div>)}
            </div>}
            <div className="flex gap-2 items-center">
              <select
                disabled={busy}
                value={u.plan}
                onChange={(e) => patch(u.id, { plan: e.target.value })}
                className="flex-1 bg-canvas rounded-lg p-2"
              >
                {plans.map((p) => (
                  <option key={p.slug} value={p.slug}>
                    {p.name}
                  </option>
                ))}
              </select>
              <button
                disabled={busy}
                className="px-3 py-2 rounded-lg bg-surface-subtle font-bold"
                onClick={() => patch(u.id, { is_active: !u.is_active })}
              >
                {u.is_active ? "قطع دسترسی" : "فعال‌سازی"}
              </button>
            </div>
          </div>
        ))}
        {users.length === 0 && <p className="text-sm text-ink-muted">هنوز کاربری نیست.</p>}
      </div>
    </div>
  );
}
