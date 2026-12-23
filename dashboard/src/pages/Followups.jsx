import { useState } from "react";
import { CalendarClock, CheckCircle2, RefreshCw } from "lucide-react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { clearCache, useApi } from "../lib/useApi";
import { capitalize, customerName, dateTime } from "../lib/format";

const FILTERS = ["pending", "completed", "cancelled", "all"];

function toLocalInput(value) {
  const date = new Date(value);
  date.setMinutes(date.getMinutes() - date.getTimezoneOffset());
  return date.toISOString().slice(0, 16);
}

export default function Followups({ session }) {
  const token = session.access_token;
  const [filter, setFilter] = useState("pending");
  const [savingId, setSavingId] = useState("");
  const [editingId, setEditingId] = useState("");
  const [newDate, setNewDate] = useState("");
  const [actionError, setActionError] = useState("");

  const request = useApi(
    `followups:${filter}`,
    () => api.followups(token, filter === "all" ? undefined : filter),
    { keepPrevious: true },
  );

  const items = request.data?.items || [];
  const error = actionError || request.error;
  const now = new Date();

  async function update(id, payload) {
    setSavingId(id);
    setActionError("");

    try {
      await api.updateFollowup(token, id, payload);
      clearCache("followups:");
      clearCache("dashboard:");
      setEditingId("");
      await request.reload();
    } catch (err) {
      setActionError(err.message);
    } finally {
      setSavingId("");
    }
  }

  function saveDate(id) {
    const date = new Date(newDate);

    if (!newDate || Number.isNaN(date.getTime())) {
      setActionError("Choose a valid date and time.");
      return;
    }

    update(id, { due_at: date.toISOString() });
  }

  return (
    <div className="page-stack">
      <div className="page-toolbar">
        <div className="tabs" role="tablist">
          {FILTERS.map((value) => (
            <button
              key={value}
              role="tab"
              aria-selected={filter === value}
              className={filter === value ? "tab active" : "tab"}
              onClick={() => setFilter(value)}
            >
              {capitalize(value)}
            </button>
          ))}
        </div>

        <button
          className="secondary-button"
          onClick={request.reload}
          disabled={request.refreshing}
        >
          <RefreshCw size={15} className={request.refreshing ? "spin" : ""} /> Refresh
        </button>
      </div>

      {error && <div className="error-banner">{error}</div>}

      <section className="panel">
        {request.loading ? (
          <div className="loading-state">Loading follow-ups...</div>
        ) : items.length === 0 ? (
          <div className="empty-state">
            <CalendarClock size={26} />
            <strong>No {filter === "all" ? "" : filter} follow-ups</strong>
            <span>Schedule one from the Leads page.</span>
          </div>
        ) : (
          <div className="followup-list">
            {items.map((item) => {
              const overdue = item.status === "pending" && new Date(item.due_at) < now;
              const lead = item.leads || {};
              const product = lead.product_model || lead.interested_product;

              return (
                <article className="followup-row" key={item.id}>
                  <div className={`followup-icon ${overdue ? "overdue" : ""}`}>
                    <CalendarClock size={18} />
                  </div>

                  <div className="followup-main">
                    <Link to={`/leads/${item.lead_id}`} className="lead-name">
                      {customerName(item.customers)}
                    </Link>
                    <span className="lead-meta">
                      {[item.customers?.phone_e164, product, item.note].filter(Boolean).join(" · ")}
                    </span>
                  </div>

                  <div className="followup-due">
                    <strong>{dateTime(item.due_at)}</strong>
                    <span className={`status-pill ${overdue ? "followup-overdue" : `followup-${item.status}`}`}>
                      {overdue ? "Overdue" : capitalize(item.status)}
                    </span>
                  </div>

                  <div className="followup-actions">
                    {item.status === "pending" && editingId !== item.id && (
                      <>
                        <button
                          className="secondary-button small"
                          disabled={savingId === item.id}
                          onClick={() => {
                            setEditingId(item.id);
                            setNewDate(toLocalInput(item.due_at));
                          }}
                        >
                          Reschedule
                        </button>
                        <button
                          className="success-button small"
                          disabled={savingId === item.id}
                          onClick={() => update(item.id, { status: "completed" })}
                        >
                          <CheckCircle2 size={15} /> Done
                        </button>
                      </>
                    )}

                    {editingId === item.id && (
                      <>
                        <input
                          type="datetime-local"
                          value={newDate}
                          onChange={(event) => setNewDate(event.target.value)}
                          aria-label="New date and time"
                        />
                        <button
                          className="primary-button small"
                          disabled={savingId === item.id}
                          onClick={() => saveDate(item.id)}
                        >
                          Save
                        </button>
                        <button className="secondary-button small" onClick={() => setEditingId("")}>
                          Cancel
                        </button>
                      </>
                    )}
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
