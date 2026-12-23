import {
  Users, UserPlus, Flame, CalendarClock, BadgeCheck,
  ArrowUpRight, RefreshCw,
} from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../lib/api";
import { useApi } from "../lib/useApi";
import {
  capitalize, customerName, hasName, lastActivity, money, productName,
  scoreLevel, timeAgo,
} from "../lib/format";

const cards = [
  { key: "total_leads", label: "Total leads", icon: Users, to: "/leads" },
  { key: "new_leads", label: "New leads", icon: UserPlus, to: "/leads?status=new" },
  { key: "high_intent_leads", label: "High intent (80+)", icon: Flame, to: "/leads?min_intent=80" },
  { key: "pending_followups", label: "Pending follow-ups", icon: CalendarClock, to: "/followups" },
  { key: "converted_leads", label: "Converted", icon: BadgeCheck, to: "/leads?status=converted" },
];

export default function Dashboard({ session }) {
  const token = session.access_token;
  const navigate = useNavigate();

  const summary = useApi("dashboard:summary", () => api.dashboard(token));
  const recent = useApi("dashboard:recent", () =>
    api.leads(token, { limit: 8, sort: "newest" })
  );

  const leads = recent.data?.items || [];
  const refreshing = summary.refreshing || recent.refreshing;
  const error = summary.error || recent.error;

  function refresh() {
    summary.reload();
    recent.reload();
  }

  return (
    <div className="page-stack">
      <div className="page-toolbar">
        <p className="muted">Live view of your WhatsApp customer pipeline.</p>
        <button className="secondary-button" onClick={refresh} disabled={refreshing}>
          <RefreshCw size={15} className={refreshing ? "spin" : ""} /> Refresh
        </button>
      </div>

      {error && <div className="error-banner">{error}</div>}

      <section className="stats-grid">
        {cards.map(({ key, label, icon: Icon, to }) => (
          <Link className="stat-card" key={key} to={to}>
            <div className="stat-top">
              <span>{label}</span>
              <span className="stat-icon"><Icon size={17} /></span>
            </div>
            <strong className="stat-value">
              {summary.loading ? <span className="skeleton-block skeleton-number" /> : (summary.data?.[key] ?? 0).toLocaleString("en-IN")}
            </strong>
          </Link>
        ))}
      </section>

      <section className="panel">
        <div className="panel-heading">
          <div>
            <h3>Recent activity</h3>
            <p className="muted">Leads ordered by their latest WhatsApp message.</p>
          </div>
          <Link className="text-link" to="/leads">View all leads <ArrowUpRight size={15} /></Link>
        </div>

        {recent.loading ? (
          <div className="loading-state">Loading leads...</div>
        ) : leads.length === 0 ? (
          <div className="empty-state">
            <Users size={26} />
            <strong>No leads yet</strong>
            <span>New customer enquiries will appear here.</span>
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Customer</th>
                  <th>Interested in</th>
                  <th>Budget</th>
                  <th>Intent</th>
                  <th>Status</th>
                  <th>Last message</th>
                </tr>
              </thead>
              <tbody>
                {leads.map((lead) => {
                  const level = scoreLevel(lead.intent_score);
                  const status = lead.status || "new";

                  return (
                    <tr
                      key={lead.id}
                      className="clickable"
                      onClick={(event) => {
                        if (!event.target.closest("a, button")) navigate(`/leads/${lead.id}`);
                      }}
                    >
                      <td>
                        <Link className="customer-link" to={`/leads/${lead.id}`}>
                          {customerName(lead.customers)}
                        </Link>
                        <small>{hasName(lead.customers) ? lead.customers.phone_e164 : "No WhatsApp name"}</small>
                      </td>
                      <td>{productName(lead) || <span className="muted">Not specified</span>}</td>
                      <td>{money(lead.budget) || <span className="muted">—</span>}</td>
                      <td>
                        <span className={`score-badge tone-${level.tone}`}>
                          {lead.intent_score ?? 0} · {level.label}
                        </span>
                      </td>
                      <td><span className={`status-pill status-${status}`}>{capitalize(status)}</span></td>
                      <td className="nowrap" title={new Date(lastActivity(lead)).toLocaleString("en-IN")}>
                        {timeAgo(lastActivity(lead))}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
