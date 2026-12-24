import { useEffect, useRef } from "react";
import { ArrowLeft, MessageCircle, RefreshCw } from "lucide-react";
import { Link, useParams } from "react-router-dom";
import { api } from "../lib/api";
import { useApi } from "../lib/useApi";
import {
  capitalize, customerName, dateTime, initials, lastActivity, money,
  productName, scoreLevel, timeAgo,
} from "../lib/format";

// Offers consent from the WhatsApp buttons at the end of the chat.
function offersLabel(customer) {
  if (customer.offers_opt_in === true) return "✅ Wants offers";
  if (customer.offers_opt_in === false) return "No offers";
  if (customer.offers_asked_at) return "Asked, no answer";
  return "Not asked";
}

export default function LeadDetails({ session }) {
  const { leadId } = useParams();
  const { data, error, loading, refreshing, reload } = useApi(
    `lead:${leadId}`,
    () => api.lead(session.access_token, leadId)
  );
  const thread = useRef(null);
  const messages = data?.messages;

  // Open the conversation at the newest message.
  useEffect(() => {
    if (thread.current) thread.current.scrollTop = thread.current.scrollHeight;
  }, [messages]);

  const header = (
    <div className="page-toolbar">
      <Link to="/leads" className="back-link"><ArrowLeft size={16} /> Back to leads</Link>
      <button className="secondary-button" onClick={reload} disabled={refreshing || loading}>
        <RefreshCw size={15} className={refreshing ? "spin" : ""} /> Refresh
      </button>
    </div>
  );

  if (loading) {
    return (
      <div className="page-stack">
        {header}
        <div className="panel loading-state">Loading lead...</div>
      </div>
    );
  }

  if (!data) {
    return (
      <div className="page-stack">
        {header}
        <div className="error-banner">{error || "Lead not found."}</div>
      </div>
    );
  }

  const { lead, customer = {}, followups = [] } = data;
  const level = scoreLevel(lead.intent_score);
  const status = lead.status || "new";

  return (
    <div className="page-stack">
      {header}
      {error && <div className="error-banner">{error}</div>}

      <section className="detail-grid">
        <div className="panel profile-panel">
          <div className="profile-top">
            <div className="lead-avatar large">{initials(customer)}</div>
            <div>
              <h2>{customerName(customer)}</h2>
              <p className="muted">{customer.phone_e164 || "No phone number"}</p>
            </div>
          </div>

          <dl className="detail-fields">
            <div><dt>Status</dt><dd><span className={`status-pill status-${status}`}>{capitalize(status)}</span></dd></div>
            <div><dt>Intent</dt><dd><span className={`score-badge tone-${level.tone}`}>{lead.intent_score ?? 0} · {level.label}</span></dd></div>
            <div><dt>Interested in</dt><dd>{productName(lead) || "Not specified"}</dd></div>
            <div><dt>Budget</dt><dd>{money(lead.budget) || "Not specified"}</dd></div>
            <div><dt>Last message</dt><dd title={dateTime(lastActivity(lead))}>{timeAgo(lastActivity(lead))}</dd></div>
            <div><dt>First contact</dt><dd>{dateTime(lead.created_at)}</dd></div>
            <div><dt>Source</dt><dd>{capitalize(lead.source || "—")}</dd></div>
            <div><dt>Offers</dt><dd title={customer.offers_opt_in_at ? dateTime(customer.offers_opt_in_at) : undefined}>{offersLabel(customer)}</dd></div>
          </dl>

          <h3 className="subsection-title">Follow-ups</h3>
          {followups.length === 0 ? (
            <p className="muted small">No follow-ups scheduled.</p>
          ) : (
            <ul className="mini-followups">
              {followups.map((item) => (
                <li key={item.id}>
                  <span>
                    <strong>{dateTime(item.due_at)}</strong>
                    {item.note && <small>{item.note}</small>}
                  </span>
                  <span className={`status-pill followup-${item.status}`}>{capitalize(item.status)}</span>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="panel conversation-panel">
          <div className="panel-heading">
            <div>
              <h3>WhatsApp conversation</h3>
              <p className="muted">{messages.length} messages</p>
            </div>
          </div>

          <div className="conversation-thread" ref={thread}>
            {messages.length === 0 ? (
              <div className="empty-state">
                <MessageCircle size={26} />
                <strong>No messages yet</strong>
                <span>This customer's messages will appear here.</span>
              </div>
            ) : messages.map((message) => (
              <div
                key={message.id}
                className={`message-row ${message.direction === "outbound" ? "message-outbound" : "message-inbound"}`}
              >
                <div className="message-bubble">
                  <p>{message.body || `[${message.message_type || "message"}]`}</p>
                  <small>{dateTime(message.created_at)}</small>
                </div>
              </div>
            ))}
          </div>
        </div>
      </section>
    </div>
  );
}
