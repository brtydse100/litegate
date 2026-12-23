import { useState, type ReactNode } from "react";
import {
  ArrowUpRight,
  KeyRound,
  Plus,
  RefreshCw,
  RotateCcw,
} from "lucide-react";
import PersonalKeySecret from "../components/PersonalKeySecret";
import DismissibleMessage from "../components/DismissibleMessage";
import { keyToken } from "../components/BulkKeyEditor";
import { formatUsd } from "../formatUsd";
import {
  allowedModels,
  budgetSummary,
  isKeyExpired,
  parseLiteLLMDate,
  type BudgetSummary,
} from "../keyBudget";
import type { KeyInfo } from "../types";
import { buttonPrimary, buttonSecondary } from "../components/ui";

export function keyAccessStatus(key: KeyInfo) {
  if (key.blocked) return "Blocked";
  if (isKeyExpired(key.expires)) return "Expired";
  if (key.policy_error) return "Needs attention";
  if (key.user_budget_available === false)
    return key.policy_notice ? "Updating" : "Budget details unavailable";
  if (
    (key.max_budget != null && key.spend >= key.max_budget) ||
    (key.user_budget != null &&
      key.user_spend != null &&
      key.user_spend >= key.user_budget)
  )
    return "Budget reached";
  return "Ready";
}

const shortDate = (date: Date) =>
  date.toLocaleDateString(undefined, { month: "short", day: "numeric" });

const card = "rounded-2xl border border-line-soft bg-card";

/** LiteLLM's masked `key_name` (e.g. `sk-...7f3a`) with a longer mask. */
export function maskedKey(key: KeyInfo) {
  const name = key.key_name?.trim();
  const match = name?.match(/^(.*?)\.{3,}(.+)$/);
  if (match) return `${match[1]}••••••••••••••••${match[2]}`;
  return "sk-••••••••••••••••";
}

function BudgetRing({ summary }: { summary: BudgetSummary }) {
  const radius = 86;
  const circumference = 2 * Math.PI * radius;
  const remaining = summary.remaining ?? 0;
  const color =
    remaining <= 0.1
      ? "rgb(var(--danger))"
      : remaining <= 0.25
        ? "rgb(var(--orange))"
        : "rgb(var(--blue))";
  const percent = Math.round(remaining * 100);
  return (
    <div className="relative h-[200px] w-[200px]">
      <svg
        width="200"
        height="200"
        viewBox="0 0 200 200"
        role="img"
        aria-label={
          summary.available && summary.budget != null
            ? `${percent}% of budget remaining`
            : "Budget unavailable"
        }
      >
        <circle
          cx="100"
          cy="100"
          r={radius}
          fill="none"
          stroke="rgb(var(--well))"
          strokeWidth="14"
        />
        {summary.available && summary.budget != null && remaining > 0 && (
          <circle
            cx="100"
            cy="100"
            r={radius}
            fill="none"
            stroke={color}
            strokeWidth="14"
            strokeLinecap="round"
            strokeDasharray={`${remaining * circumference} ${circumference}`}
            transform="rotate(-90 100 100)"
          />
        )}
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center gap-0.5">
        {summary.available ? (
          <>
            <span className="text-[13px] text-ink-4">left to spend</span>
            <span className="text-[38px] font-semibold tabular-nums tracking-[-0.02em] text-ink">
              {formatUsd(summary.left ?? 0)}
            </span>
            <span className="text-[13px] text-ink-4">
              of {formatUsd(summary.budget ?? 0)}
            </span>
          </>
        ) : (
          <>
            <span className="text-[13px] text-ink-4">budget</span>
            <span className="text-2xl font-semibold text-ink">Unavailable</span>
          </>
        )}
      </div>
    </div>
  );
}

function Stat({ value, label }: { value: ReactNode; label: string }) {
  return (
    <div>
      <p className="mb-0.5 text-lg font-semibold tabular-nums text-ink">
        {value}
      </p>
      {label}
    </div>
  );
}

export function BudgetCard({ keyInfo }: { keyInfo: KeyInfo }) {
  const summary = budgetSummary(keyInfo);
  const unlimited = summary.available && summary.budget == null;
  const window = keyInfo.budget_window;
  const until = window?.until
    ? new Date(window.until).toLocaleString(undefined, {
        weekday: "short",
        hour: "2-digit",
        minute: "2-digit",
      })
    : null;
  const refill = window
    ? window.name
      ? `${window.name} window${until ? `, until ${until}` : ""}`
      : `No budget window is open${until ? `. The next one opens ${until}` : ""}`
    : summary.budget != null && summary.periodLabel
      ? summary.resetAt && summary.daysUntilReset != null
        ? `Refills to ${formatUsd(summary.budget)} in ${summary.daysUntilReset} day${
            summary.daysUntilReset === 1 ? "" : "s"
          } · ${shortDate(summary.resetAt)}`
        : `Refills to ${formatUsd(summary.budget)} every ${summary.periodLabel}`
      : null;
  return (
    <section
      aria-label="Budget"
      className={`${card} flex flex-col items-center gap-[18px] px-7 pb-7 pt-9`}
    >
      {unlimited ? (
        <div className="flex flex-col items-center gap-1 py-6 text-center">
          <span className="text-[13px] text-ink-4">
            {window?.name ? "spent this window" : "spent so far"}
          </span>
          <span className="text-[38px] font-semibold tabular-nums tracking-[-0.02em] text-ink">
            {formatUsd(summary.spent)}
          </span>
          <span className="text-[13px] text-ink-4">
            {window?.team_budget != null
              ? `No personal limit. Your team shares ${formatUsd(window.team_budget)}`
              : "No budget limit"}
          </span>
        </div>
      ) : (
        <BudgetRing summary={summary} />
      )}
      {refill && summary.available && (
        <p className="inline-flex items-center gap-2 rounded-full bg-well px-3.5 py-1.5 text-[13px] font-medium text-ink-3">
          <RotateCcw size={14} aria-hidden="true" />
          {refill}
        </p>
      )}
      {window ? (
        <div className="grid w-full max-w-[480px] grid-cols-2 text-center text-[13px] text-ink-4">
          <Stat
            value={summary.available ? formatUsd(summary.spent) : "Unavailable"}
            label="spent"
          />
          <Stat
            value={
              window.team_budget == null
                ? "Unlimited"
                : formatUsd(window.team_budget)
            }
            label="team budget now"
          />
        </div>
      ) : (
        <div className="grid w-full max-w-[480px] grid-cols-3 text-center text-[13px] text-ink-4">
          <Stat
            value={summary.available ? formatUsd(summary.spent) : "Unavailable"}
            label="spent"
          />
          <Stat
            value={
              summary.available && summary.perDay != null
                ? `~${formatUsd(summary.perDay)}`
                : "—"
            }
            label="per day"
          />
          <Stat
            value={
              !summary.available || summary.onTrack == null ? (
                "—"
              ) : summary.onTrack ? (
                "On track"
              ) : (
                <span className="text-orange-ink">Over pace</span>
              )
            }
            label="at this pace"
          />
        </div>
      )}
    </section>
  );
}

const bigButton =
  "flex min-h-[52px] w-full items-center justify-center gap-2.5 rounded-xl bg-blue-solid px-6 py-3.5 text-[17px] font-semibold text-paper transition-[filter] duration-150 hover:brightness-110 active:brightness-95 disabled:opacity-40";

export function KeyCard({
  keyInfo,
  initialSecret,
  canReveal,
  onHide,
  action,
}: {
  keyInfo: KeyInfo;
  initialSecret?: string | null;
  canReveal: boolean;
  onHide: () => void;
  /** Regenerate button or its confirmation, supplied by the page. */
  action?: ReactNode;
}) {
  return (
    <section aria-label="Key" className={`${card} flex flex-col gap-4 p-6`}>
      <h2 className="text-[15px] font-semibold text-ink">
        Your API key
        {keyInfo.key_alias && (
          <span className="ml-2 font-mono text-[13px] font-normal text-ink-4">
            {keyInfo.key_alias}
          </span>
        )}
      </h2>
      <PersonalKeySecret
        identifier={keyToken(keyInfo)}
        canReveal={canReveal}
        initialSecret={initialSecret}
        onHide={onHide}
        preview={maskedKey(keyInfo)}
      />
      {action}
      {keyInfo.policy_error && (
        <DismissibleMessage
          role="alert"
          messageKey={keyInfo.policy_error}
          className="rounded-xl bg-orange-tint px-4 py-3 text-sm text-orange-ink"
        >
          <p>{keyInfo.policy_error}</p>
          {keyInfo.organization_managed && (
            <p className="mt-1">
              Administrators see this message on their Organization page. If it
              is not fixed soon, send it to your administrator.
            </p>
          )}
        </DismissibleMessage>
      )}
      {keyInfo.policy_notice && (
        <DismissibleMessage
          messageKey={keyInfo.policy_notice}
          className="rounded-xl bg-blue-tint px-4 py-3 text-sm text-blue-ink"
        >
          {keyInfo.policy_notice}
        </DismissibleMessage>
      )}
    </section>
  );
}

const closedNoticeKey = "extra-keys-notice-closed";

/** Keys this browser's reader already closed the notice for. */
function closedNotices(): string[] {
  try {
    const stored: unknown = JSON.parse(
      localStorage.getItem(closedNoticeKey) ?? "[]",
    );
    return Array.isArray(stored) ? stored.map(String) : [];
  } catch {
    return [];
  }
}

/** Names the person's blocked extra keys; never their secrets. */
export function ExtraKeysNotice({ keys }: { keys: KeyInfo[] }) {
  const closed = closedNotices();
  const ids = keys.map((key) => key.token ?? key.key_alias ?? "");
  // Closing it is final until another key is blocked.
  if (ids.every((id) => closed.includes(id))) return null;
  const names = keys
    .map((key) => `“${key.key_alias || key.key_name || "unnamed key"}”`)
    .join(", ");
  return (
    <DismissibleMessage
      messageKey={ids.join()}
      onDismiss={() =>
        localStorage.setItem(
          closedNoticeKey,
          JSON.stringify([...new Set([...closed, ...ids])]),
        )
      }
      className="rounded-xl bg-orange-tint px-4 py-3 text-sm text-orange-ink"
    >
      <p className="break-words font-semibold">Extra keys blocked: {names}</p>
      <p className="mt-1">
        LiteGate gives each person one key, so extra keys created outside it no
        longer work. Use your LiteGate key on this page instead. What the
        blocked keys spent still counts toward your budget. If you need one
        back, ask an administrator.
      </p>
    </DismissibleMessage>
  );
}

export function RegenerateButton({
  paused,
  onClick,
}: {
  paused: boolean;
  onClick: () => void;
}) {
  return (
    <>
      <button
        type="button"
        onClick={onClick}
        disabled={paused}
        className={bigButton}
      >
        <RefreshCw size={19} strokeWidth={2.2} aria-hidden="true" />
        {paused ? "Regeneration paused" : "Regenerate key"}
      </button>
      <p className="-mt-1 text-center text-[13px] text-ink-4">
        Lost it or think it leaked? Your spend carries over.
      </p>
    </>
  );
}

export function RegenerateConfirm({
  pending,
  paused,
  onConfirm,
  onCancel,
}: {
  pending: boolean;
  paused: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <div
      role="group"
      aria-label="Confirm key replacement"
      className="rounded-xl bg-orange-tint p-5"
    >
      <p className="text-sm font-semibold text-ink">Replace the current key?</p>
      <p className="mt-1 text-sm text-ink-3">
        The old key stops working immediately. Replacing it can take about 15
        seconds while its usage is carried over.
      </p>
      <div className="mt-4 flex flex-wrap gap-2">
        <button
          type="button"
          onClick={onConfirm}
          disabled={pending || paused}
          className={buttonPrimary}
        >
          {pending
            ? "Replacing..."
            : paused
              ? "Temporarily paused"
              : "Replace key"}
        </button>
        <button type="button" onClick={onCancel} className={buttonSecondary}>
          Cancel
        </button>
      </div>
    </div>
  );
}

export function CreateKeyCard({
  pending,
  paused,
  savedKeys,
  onCreate,
}: {
  pending: boolean;
  paused: boolean;
  /** LiteGate stores key secrets, so they can be shown again later. */
  savedKeys: boolean;
  onCreate: () => void;
}) {
  return (
    <section
      aria-label="Create key"
      className="flex flex-col items-center gap-3 rounded-2xl border border-line-soft bg-card px-8 py-12 text-center"
    >
      <span
        aria-hidden="true"
        className="inline-flex h-14 w-14 items-center justify-center rounded-[14px] bg-blue-tint text-blue"
      >
        <KeyRound size={28} />
      </span>
      <h2 className="text-[22px] font-semibold tracking-[-0.01em] text-ink">
        You don’t have an API key yet
      </h2>
      <p className="max-w-[460px] text-[15px] leading-normal text-ink-4">
        Create one to start sending requests through the gateway.
      </p>
      <button
        type="button"
        onClick={onCreate}
        disabled={pending || paused}
        className="mt-3 inline-flex min-h-[52px] items-center gap-2.5 rounded-xl bg-blue-solid px-8 py-3.5 text-[17px] font-semibold text-paper transition-[filter] duration-150 hover:brightness-110 active:brightness-95 disabled:opacity-40"
      >
        <Plus size={20} strokeWidth={2.4} aria-hidden="true" />
        {pending
          ? "Creating..."
          : paused
            ? "Key actions paused"
            : "Create my API key"}
      </button>
      <p className="text-[13px] text-ink-4">
        {savedKeys
          ? "Saved keys can be shown again when you need them."
          : "The secret is shown once, so copy it straight away."}
      </p>
    </section>
  );
}

const statusTone: Record<string, { label: string; dot: string }> = {
  Ready: { label: "Active", dot: "bg-green" },
  "No key": { label: "No key yet", dot: "bg-ink-5" },
  Blocked: { label: "Blocked", dot: "bg-danger" },
  Expired: { label: "Expired", dot: "bg-danger" },
  "Budget reached": { label: "Budget reached", dot: "bg-orange" },
};

export function StatusCard({
  keyInfo,
  status,
}: {
  keyInfo?: KeyInfo;
  status: string;
}) {
  const tone = statusTone[status] ?? { label: status, dot: "bg-orange" };
  const path = keyInfo?.organization_path?.filter(Boolean) ?? [];
  const team = path.length ? path[path.length - 1] : keyInfo?.team_id;
  const summary = keyInfo ? budgetSummary(keyInfo) : null;
  const used =
    summary?.available && summary.budget
      ? Math.min(100, Math.round((summary.spent / summary.budget) * 100))
      : null;
  return (
    <div className={`${card} divide-y divide-line-soft px-5 py-1 text-sm`}>
      <div className="flex items-center justify-between gap-3 py-3">
        <span className="text-ink-4">Status</span>
        <span className="inline-flex items-center gap-1.5 rounded-full bg-well px-2.5 py-1 text-[13px] font-medium text-ink">
          <span className={`h-2 w-2 rounded-full ${tone.dot}`} />
          {tone.label}
        </span>
      </div>
      {/* "Needs attention" and "Updating" have their own messages, so they
          never show a second one; "Ready" and "No key" need none. */}
      {!["Ready", "No key", "Needs attention", "Updating"].includes(status) && (
        <p className="py-3 text-[13px] text-ink-4">
          Key status: {tone.label}. Contact an administrator if you need help.
        </p>
      )}
      {team && (
        <div className="flex items-baseline gap-3 py-3">
          <span className="shrink-0 text-ink-4">Team</span>
          <span className="min-w-0 flex-1 text-right">
            <span className="block break-words font-medium text-ink">
              {team}
            </span>
            <span className="mt-0.5 block break-words text-[13px] text-ink-4">
              Assigned through {path.length ? path.join(" › ") : team}
            </span>
          </span>
        </div>
      )}
      {used != null && (
        <div className="flex flex-col gap-2 py-3.5">
          <span className="block h-1.5 rounded-full bg-well">
            <span
              className="block h-1.5 rounded-full bg-blue"
              style={{ width: `${used}%` }}
            />
          </span>
          <span className="flex justify-between text-[13px] text-ink-4">
            <span>{used}% of budget used</span>
            {summary?.resetAt && <span>{shortDate(summary.resetAt)}</span>}
          </span>
        </div>
      )}
    </div>
  );
}

export function DetailsCard({ keys }: { keys: KeyInfo[] }) {
  const [expanded, setExpanded] = useState(false);
  const first = keys[0];
  const unrestricted = keys.some((key) => allowedModels(key.models) === null);
  const models = unrestricted
    ? null
    : (allowedModels(keys.flatMap((key) => key.models ?? [])) ?? []);
  const rows: Array<[string, ReactNode]> = [];
  if (first) {
    rows.push([
      "Models",
      models == null ? (
        "All models"
      ) : models.length <= 3 ? (
        models.map((model, index) => (
          <span key={model}>
            <span className="whitespace-nowrap">{model}</span>
            {index < models.length - 1 ? ", " : ""}
          </span>
        ))
      ) : (
        <button
          type="button"
          aria-expanded={expanded}
          aria-controls="accessible-models"
          onClick={() => setExpanded((value) => !value)}
          className="text-right text-blue-ink underline-offset-2 hover:underline"
        >
          {models.length} models
        </button>
      ),
    ]);
    if (first.rpm_limit != null)
      rows.push(["Rate limit", `${first.rpm_limit.toLocaleString()} / min`]);
    if (first.expires)
      rows.push([
        "Expires",
        parseLiteLLMDate(first.expires).toLocaleDateString(undefined, {
          month: "short",
          day: "numeric",
          year: "numeric",
        }),
      ]);
  }
  if (!rows.length) return null;
  return (
    <div className={`${card} px-5 py-1 text-sm`}>
      <dl className="divide-y divide-line-soft">
        {rows.map(([label, value]) => (
          <div key={label} className="flex items-baseline gap-3 py-3">
            <dt className="shrink-0 text-ink-4">{label}</dt>
            <dd className="min-w-0 flex-1 text-right text-ink">{value}</dd>
          </div>
        ))}
      </dl>
      {expanded && models && (
        <ul
          id="accessible-models"
          aria-label="Accessible models"
          className="flex flex-wrap gap-1.5 border-t border-line-soft py-3"
        >
          {models.map((model) => (
            <li
              key={model}
              className="rounded-md bg-well px-2 py-1 font-mono text-xs text-ink-2"
            >
              {model}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function LinkCard({
  links,
}: {
  links: Array<{ href: string; label: string }>;
}) {
  if (!links.length) return null;
  return (
    <div className={`${card} flex flex-col px-5 py-1 text-sm`}>
      {links.map((link, index) => (
        <a
          key={link.href}
          href={link.href}
          target="_blank"
          rel="noreferrer"
          className={`flex min-h-11 items-center justify-between py-2 text-blue-ink no-underline hover:underline ${
            index < links.length - 1 ? "border-b border-line-soft" : ""
          }`}
        >
          {link.label} <ArrowUpRight size={15} aria-hidden="true" />
        </a>
      ))}
    </div>
  );
}
