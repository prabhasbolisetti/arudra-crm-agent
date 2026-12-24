import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import {
  Search,
  RefreshCw,
  ChevronRight,
  CalendarPlus,
  Phone,
  PhoneCall,
  Clock3,
  CheckCircle2,
  AlertCircle,
  MessageCircle,
  X,
} from "lucide-react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import ExportLeads from "../components/ExportLeads";
import { clearCache, useApi } from "../lib/useApi";
import {
  capitalize, customerName, dayGroup, hasName, initials, lastActivity, money,
  productName, scoreLevel, timeAgo, toneIndex,
} from "../lib/format";

const STATUSES = ["new", "interested", "negotiating", "converted", "lost"];
const PAGE_SIZE = 50;
const DAY_GROUPS = ["Today", "Yesterday", "Older"];
const DAY_FILTERS = [["", "All"], ["today", "Today"], ["yesterday", "Yesterday"], ["older", "Older"]];

// Start and end of the chosen day in the browser's timezone, for the API.
function dayRange(day) {
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);

  if (day === "today") return { date_from: today.toISOString() };
  if (day === "yesterday") return { date_from: yesterday.toISOString(), date_to: today.toISOString() };
  if (day === "older") return { date_to: yesterday.toISOString() };
  return {};
}

// Clicks on controls inside a row must not open the lead.
const INTERACTIVE = "a, button, select, input, label, textarea, .followup-editor";

// Leads page lists leads not called yet; Calls done lists the called ones.
const MODES = {
  leads: {
    callDone: false,
    sort: "newest",
    noun: "leads",
    emptyTitle: "No leads waiting for a call",
    emptyText: "New WhatsApp enquiries appear here. Called leads move to Calls done.",
  },
  calls: {
    callDone: true,
    sort: "called",
    noun: "calls",
    emptyTitle: "No calls done yet",
    emptyText: "Tick “Call done” on the Leads page after calling a customer.",
  },
};

function getFollowupState(items = []) {
  const pending = items
    .filter((item) => item.status === "pending")
    .sort((a, b) => new Date(a.due_at) - new Date(b.due_at));

  if (pending.length) {
    const overdue = new Date(pending[0].due_at) < new Date();

    return overdue
      ? { label: "Follow-up overdue", type: "pending", icon: AlertCircle }
      : { label: "Follow-up set", type: "scheduled", icon: Clock3 };
  }

  if (items.some((item) => item.status === "completed")) {
    return { label: "Follow-up done", type: "completed", icon: CheckCircle2 };
  }

  return { label: "No follow-up", type: "none", icon: Clock3 };
}

function SkeletonRows() {
  return Array.from({ length: 6 }).map((_, index) => (
    <div className="lead-row lead-skeleton" key={index} aria-hidden="true">
      <div className="skeleton-block skeleton-avatar" />
      <div className="skeleton-copy">
        <div className="skeleton-block skeleton-name" />
        <div className="skeleton-block skeleton-meta" />
      </div>
    </div>
  ));
}

export default function Leads({ session, mode = "leads" }) {
  const config = MODES[mode];
  const token = session.access_token;
  const [searchParams, setSearchParams] = useSearchParams();

  const status = searchParams.get("status") || "";
  const minIntent = searchParams.get("min_intent") || "";
  const day = searchParams.get("day") || "";
  const sort = config.sort;
  const navigate = useNavigate();

  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [limit, setLimit] = useState(PAGE_SIZE);
  const [savingLead, setSavingLead] = useState("");
  const [savingFollowup, setSavingFollowup] = useState("");
  const [openFollowup, setOpenFollowup] = useState("");
  const [followupDate, setFollowupDate] = useState("");
  const [followupNote, setFollowupNote] = useState("");
  const [actionError, setActionError] = useState("");
  const [toast, setToast] = useState(null);
  const toastTimer = useRef(null);

  // Wait until typing pauses before searching.
  useEffect(() => {
    const timer = setTimeout(() => setSearch(searchInput.trim()), 300);
    return () => clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => () => clearTimeout(toastTimer.current), []);

  const params = {
    search,
    status,
    min_intent: minIntent,
    call_done: config.callDone,
    ...dayRange(day),
    sort,
    limit,
    offset: 0,
  };
  const leadsRequest = useApi(
    `leads:${JSON.stringify(params)}`,
    () => api.leads(token, params),
    { keepPrevious: true },
  );
  const followupsRequest = useApi("followups:pending", () =>
    api.followups(token, "pending")
  );

  const leads = useMemo(() => leadsRequest.data?.items || [], [leadsRequest.data]);
  const total = leadsRequest.data?.count ?? leads.length;
  const error = actionError || leadsRequest.error || followupsRequest.error;
  const callTracking = leadsRequest.data?.call_tracking !== false;

  // Today / Yesterday / Older headings, by call time or last message.
  // Sorting by intent shows one list without date headings.
  const groups = useMemo(() => {
    const dateOf = sort === "called" ? (lead) => lead.call_done_at : lastActivity;
    const byLabel = new Map(DAY_GROUPS.map((label) => [label, []]));
    for (const lead of leads) byLabel.get(dayGroup(dateOf(lead))).push(lead);

    return DAY_GROUPS
      .map((label) => ({ label, items: byLabel.get(label) }))
      .filter((group) => group.items.length);
  }, [leads, sort]);

  const followupsByLead = useMemo(() => {
    const grouped = new Map();

    for (const item of followupsRequest.data?.items || []) {
      if (!grouped.has(item.lead_id)) grouped.set(item.lead_id, []);
      grouped.get(item.lead_id).push(item);
    }

    return grouped;
  }, [followupsRequest.data]);

  function setParam(name, value) {
    const next = new URLSearchParams(searchParams);
    if (value) next.set(name, value);
    else next.delete(name);
    setSearchParams(next, { replace: true });
    setLimit(PAGE_SIZE);
  }

  function refresh() {
    leadsRequest.reload();
    followupsRequest.reload();
  }

  function showToast(message, undo) {
    clearTimeout(toastTimer.current);
    setToast({ message, undo });
    toastTimer.current = setTimeout(() => setToast(null), 6000);
  }

  // The lead no longer belongs on this page, so it leaves the list at once.
  function removeLead(leadId) {
    leadsRequest.setData((current) => current && {
      ...current,
      items: current.items.filter((lead) => lead.id !== leadId),
      count: Math.max(0, (current.count || 1) - 1),
    });
  }

  function putBack(lead, index) {
    leadsRequest.setData((current) => {
      if (!current || current.items.some((item) => item.id === lead.id)) return current;
      const items = [...current.items];
      items.splice(Math.min(index, items.length), 0, lead);
      return { ...current, items, count: (current.count || 0) + 1 };
    });
  }

  // Ticking moves the lead off this page. Undo puts it back and reverses
  // the change on the server.
  async function setCallDone(lead, done, { undo = false, index } = {}) {
    const position = index ?? leads.findIndex((item) => item.id === lead.id);

    setActionError("");
    setSavingLead(lead.id);

    if (undo) putBack(lead, position);
    else removeLead(lead.id);

    try {
      await api.setCallDone(token, lead.id, done);

      // Both pages and the dashboard must refetch; keep this page's list.
      clearCache("leads:");
      clearCache("dashboard:");
      leadsRequest.setData((current) => current);

      if (!undo) {
        const name = customerName(lead.customers);
        showToast(
          done ? `${name} moved to Calls done` : `${name} moved back to Leads`,
          () => {
            setToast(null);
            setCallDone(lead, !done, { undo: true, index: position });
          },
        );
      }
    } catch (err) {
      if (undo) removeLead(lead.id);
      else putBack(lead, position);
      setActionError(err.message);
    } finally {
      setSavingLead("");
    }
  }

  async function changeStatus(leadId, newStatus) {
    const previous = leads.find((lead) => lead.id === leadId)?.status;
    const setStatus = (value) =>
      leadsRequest.setData((current) => current && {
        ...current,
        items: current.items.map((lead) =>
          lead.id === leadId ? { ...lead, status: value } : lead
        ),
      });

    setSavingLead(leadId);
    setActionError("");
    setStatus(newStatus);

    try {
      await api.updateLead(token, leadId, { status: newStatus });
      clearCache("dashboard:");
    } catch (err) {
      setStatus(previous);
      setActionError(err.message);
    } finally {
      setSavingLead("");
    }
  }

  function toggleFollowupForm(leadId) {
    setOpenFollowup(openFollowup === leadId ? "" : leadId);
    setFollowupDate("");
    setFollowupNote("");
    setActionError("");
  }

  async function saveFollowup(leadId) {
    const date = new Date(followupDate);

    if (!followupDate || Number.isNaN(date.getTime())) {
      setActionError("Choose a date and time for the follow-up.");
      return;
    }

    setSavingFollowup(leadId);
    setActionError("");

    try {
      await api.createFollowup(token, leadId, {
        due_at: date.toISOString(),
        note: followupNote.trim(),
      });

      clearCache("followups:");
      clearCache("dashboard:");
      await followupsRequest.reload();
      setOpenFollowup("");
    } catch (err) {
      setActionError(err.message);
    } finally {
      setSavingFollowup("");
    }
  }

  const filtered = Boolean(search || status || minIntent || day);

  function openLead(event, leadId) {
    if (event.target.closest(INTERACTIVE)) return;
    navigate(`/leads/${leadId}`);
  }

  function renderRow(lead) {
    const customer = lead.customers || {};
    const level = scoreLevel(lead.intent_score);
    const followup = getFollowupState(followupsByLead.get(lead.id));
    const FollowupIcon = followup.icon;
    const leadStatus = lead.status || "new";
    const called = Boolean(lead.call_done_at);
    const messagedSinceCall = called && lead.last_message_at &&
      new Date(lead.last_message_at) > new Date(lead.call_done_at);
    const details = [
      hasName(customer) ? customer.phone_e164 : "No WhatsApp name",
      productName(lead),
      money(lead.budget),
    ].filter(Boolean);
    const shownTime = mode === "calls" ? lead.call_done_at : lastActivity(lead);

    return (
      <article
        className={`lead-row clickable ${called ? "is-called" : ""}`}
        key={lead.id}
        onClick={(event) => openLead(event, lead.id)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && event.target === event.currentTarget) navigate(`/leads/${lead.id}`);
        }}
        tabIndex={0}
        aria-label={`Open conversation with ${customerName(customer)}`}
      >
        <div className={`lead-avatar avatar-tone-${toneIndex(lead.customer_id || lead.id)}`}>
          {initials(customer)}
        </div>

        <div className="lead-main">
          <Link to={`/leads/${lead.id}`} className="lead-name">
            {customerName(customer)}
          </Link>
          <div className="lead-meta">{details.join(" · ")}</div>
        </div>

        <div className="lead-chips">
          <div>
            <span className={`score-badge tone-${level.tone}`}>
              {lead.intent_score ?? 0} · {level.label}
            </span>
          </div>

          <div>
            <select
              value={leadStatus}
              disabled={savingLead === lead.id}
              onChange={(event) => changeStatus(lead.id, event.target.value)}
              className={`status-select status-${leadStatus}`}
              aria-label={`Status for ${customerName(customer)}`}
            >
              {STATUSES.map((value) => (
                <option key={value} value={value}>{capitalize(value)}</option>
              ))}
            </select>
          </div>

          <div className={`call-state call-${followup.type}`}>
            <FollowupIcon size={14} />
            <span>{followupsRequest.loading ? "…" : followup.label}</span>
          </div>

          <div className="lead-time" title={shownTime ? new Date(shownTime).toLocaleString("en-IN") : ""}>
            {mode === "calls" && <span className="muted">Called </span>}
            {timeAgo(shownTime)}
            {messagedSinceCall && (
              <span className="new-message-badge" title="Customer messaged after the call">
                <MessageCircle size={12} /> New message
              </span>
            )}
          </div>
        </div>

        <label className={`call-done-cell ${called ? "checked" : ""}`} title={called ? "Untick to move back to Leads" : "Tick after calling the customer"}>
          <input
            type="checkbox"
            checked={called}
            disabled={savingLead === lead.id || !callTracking}
            onChange={(event) => setCallDone(lead, event.target.checked)}
            aria-label={`Call done for ${customerName(customer)}`}
          />
          <span className="call-done-box" aria-hidden="true">
            <CheckCircle2 size={14} />
          </span>
          <span className="call-done-label">Call done</span>
        </label>

        <div className="lead-actions">
          <button
            className="icon-button bordered"
            onClick={() => toggleFollowupForm(lead.id)}
            aria-label="Schedule follow-up"
            title="Schedule follow-up"
          >
            <CalendarPlus size={16} />
          </button>

          {customer.phone_e164 && (
            <a
              className="icon-button bordered"
              href={`tel:${customer.phone_e164}`}
              aria-label="Call customer"
              title="Call customer"
            >
              <Phone size={16} />
            </a>
          )}

          <Link
            className="icon-button bordered"
            to={`/leads/${lead.id}`}
            aria-label="Open lead"
            title="Open lead"
          >
            <ChevronRight size={17} />
          </Link>
        </div>

        {openFollowup === lead.id && (
          <div className="followup-editor">
            <label>
              Date and time
              <input
                type="datetime-local"
                value={followupDate}
                onChange={(event) => setFollowupDate(event.target.value)}
              />
            </label>

            <label className="grow">
              Note
              <input
                type="text"
                maxLength={1000}
                placeholder="Example: Discuss exchange offer"
                value={followupNote}
                onChange={(event) => setFollowupNote(event.target.value)}
              />
            </label>

            <button
              className="primary-button"
              disabled={savingFollowup === lead.id}
              onClick={() => saveFollowup(lead.id)}
            >
              {savingFollowup === lead.id ? "Saving..." : "Save"}
            </button>

            <button className="secondary-button" onClick={() => setOpenFollowup("")}>
              Cancel
            </button>
          </div>
        )}
      </article>
    );
  }

  return (
    <div className="page-stack">
      <div className="page-toolbar">
        <p className="muted">
          {leadsRequest.loading
            ? `Loading ${config.noun}...`
            : `${leads.length} of ${total} ${config.noun}${filtered ? " match your filters" : ""}`}
        </p>
        <div className="toolbar-actions">
          <ExportLeads token={token} />
          <button
            className="secondary-button"
            onClick={refresh}
            disabled={leadsRequest.refreshing}
          >
            <RefreshCw size={15} className={leadsRequest.refreshing ? "spin" : ""} />
            Refresh
          </button>
        </div>
      </div>

      <section className="panel">
        <div className="lead-toolbar">
          <label className="lead-search">
            <Search size={17} />
            <input
              value={searchInput}
              onChange={(event) => setSearchInput(event.target.value)}
              placeholder="Search leads"
            />
            {searchInput && (
              <button
                className="clear-search"
                onClick={() => setSearchInput("")}
                aria-label="Clear search"
              >
                <X size={15} />
              </button>
            )}
          </label>

          <div className="day-tabs" role="group" aria-label="Filter by day">
            {DAY_FILTERS.map(([value, label]) => (
              <button
                key={value || "all"}
                className={day === value ? "day-tab active" : "day-tab"}
                aria-pressed={day === value}
                onClick={() => setParam("day", value)}
              >
                {label}
              </button>
            ))}
          </div>

          {status && (
            <button className="filter-chip" onClick={() => setParam("status", "")}>
              Status: {capitalize(status)} <X size={13} />
            </button>
          )}
          {minIntent && (
            <button className="filter-chip" onClick={() => setParam("min_intent", "")}>
              Intent {minIntent}+ <X size={13} />
            </button>
          )}
        </div>

        {error && <div className="error-banner inset">{error}</div>}

        {!callTracking && (
          <div className="info-banner inset">
            Call tracking is not set up yet. Run{" "}
            <code>supabase/migrations/20261223_lead_call_done.sql</code>{" "}
            in the Supabase SQL editor to enable the Call done checkbox.
          </div>
        )}

        <div className="lead-head" aria-hidden="true">
          <span />
          <span>Customer</span>
          <span>Intent</span>
          <span>Status</span>
          <span>Follow-up</span>
          <span>{mode === "calls" ? "Called" : "Last message"}</span>
          <span className="center">Call done</span>
          <span />
        </div>

        <div className="lead-list">
          {leadsRequest.loading ? (
            <SkeletonRows />
          ) : leads.length === 0 ? (
            <div className="empty-state">
              {mode === "calls" ? <PhoneCall size={26} /> : <Search size={26} />}
              <strong>{filtered ? "No matches" : config.emptyTitle}</strong>
              <span>{filtered ? "Try changing the search or filters." : config.emptyText}</span>
            </div>
          ) : groups.map((group) => (
            <Fragment key={group.label || "all"}>
              {group.label && (
                <div className="day-heading" role="heading" aria-level={3}>
                  <span>{group.label}</span>
                  <span className="day-count">{group.items.length}</span>
                </div>
              )}
              {group.items.map(renderRow)}
            </Fragment>
          ))}
        </div>

        {!leadsRequest.loading && leads.length < total && limit < 200 && (
          <div className="table-footer">
            <button
              className="secondary-button"
              onClick={() => setLimit(limit + PAGE_SIZE)}
              disabled={leadsRequest.refreshing}
            >
              Show more
            </button>
          </div>
        )}
      </section>

      {toast && (
        <div className="toast" role="status">
          <CheckCircle2 size={16} />
          <span>{toast.message}</span>
          {toast.undo && (
            <button className="toast-undo" onClick={toast.undo}>Undo</button>
          )}
          <button className="toast-close" onClick={() => setToast(null)} aria-label="Dismiss">
            <X size={14} />
          </button>
        </div>
      )}
    </div>
  );
}
