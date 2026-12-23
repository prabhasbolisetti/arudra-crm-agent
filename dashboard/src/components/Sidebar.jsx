
import {
  LayoutDashboard,
  Users,
  CalendarCheck,
  PhoneCall,
  LogOut,
  X,
} from "lucide-react";
import { NavLink } from "react-router-dom";
import logo from "../assets/arudra-logo.png";

const links = [
  { to: "/", label: "Dashboard", icon: LayoutDashboard, end: true },
  { to: "/leads", label: "Leads", icon: Users },
  { to: "/calls", label: "Calls done", icon: PhoneCall },
  { to: "/followups", label: "Follow-ups", icon: CalendarCheck },
];

export default function Sidebar({ onLogout, open, onClose }) {
  return (
    <>
      {open && (
        <button
          className="sidebar-overlay"
          onClick={onClose}
          aria-label="Close navigation"
        />
      )}

      <aside className={`sidebar ${open ? "sidebar-open" : ""}`}>
        <div className="sidebar-brand">
          <img className="brand-logo" src={logo} alt="Arudra Mobiles AM logo" />

          <div className="brand-copy-small">
            <strong>Arudra Mobiles</strong>
            <span>WhatsApp Lead CRM</span>
          </div>

          <button
            className="icon-button mobile-only"
            onClick={onClose}
            aria-label="Close sidebar"
          >
            <X size={19} />
          </button>
        </div>

        <div className="nav-caption">WORKSPACE</div>

        <nav className="side-nav">
          {links.map(({ to, label, icon: Icon, end }) => (
            <NavLink
              key={to}
              to={to}
              end={end}
              onClick={onClose}
              className={({ isActive }) =>
                isActive ? "nav-link active" : "nav-link"
              }
            >
              <Icon size={19} />
              <span>{label}</span>
            </NavLink>
          ))}
        </nav>

        <div className="sidebar-bottom">
          <div className="sidebar-status">
            <span />
            CRM connected
          </div>

          <button className="logout-button" onClick={onLogout}>
            <LogOut size={18} />
            Sign out
          </button>
        </div>
      </aside>
    </>
  );
}
