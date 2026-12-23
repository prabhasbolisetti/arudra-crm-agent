import { useEffect, useRef, useState } from "react";
import {
  BrowserRouter,
  Navigate,
  Route,
  Routes,
} from "react-router-dom";
import { supabase } from "./lib/supabase";
import { api } from "./lib/api";
import { clearCache } from "./lib/useApi";
import Login from "./pages/Login";
import Dashboard from "./pages/Dashboard";
import Leads from "./pages/Leads";
import Followups from "./pages/Followups";
import LeadDetails from "./components/LeadDetails";
import Layout from "./components/Layout";

function ProtectedApp() {
  const [session, setSession] = useState(null);
  const [checking, setChecking] = useState(true);
  const [authorized, setAuthorized] = useState(false);
  const [authError, setAuthError] = useState("");

  // The user already confirmed as admin. Token refreshes for the same
  // user only swap the token and never show the loading screen again.
  const verifiedUser = useRef(null);

  useEffect(() => {
    let mounted = true;

    async function validateSession(currentSession) {
      if (!mounted) return;

      if (!currentSession) {
        verifiedUser.current = null;
        setSession(null);
        setAuthorized(false);
        setAuthError("");
        setChecking(false);
        return;
      }

      setSession(currentSession);

      if (verifiedUser.current === currentSession.user?.id) {
        return;
      }

      setChecking(true);
      setAuthError("");

      try {
        await api.me(currentSession.access_token);

        if (mounted) {
          verifiedUser.current = currentSession.user?.id;
          setAuthorized(true);

          // Login email: one per sign-in (refreshes don't resend).
          api.recordLogin(currentSession.access_token).catch(() => {});
        }
      } catch (error) {
        if (mounted) {
          setAuthorized(false);
          setAuthError(error.message);
        }
      } finally {
        if (mounted) setChecking(false);
      }
    }

    supabase.auth.getSession().then(({ data }) => {
      validateSession(data.session);
    });

    const { data: listener } = supabase.auth.onAuthStateChange(
      (_event, newSession) => {
        validateSession(newSession);
      }
    );

    return () => {
      mounted = false;
      listener.subscription.unsubscribe();
    };
  }, []);

  async function logout() {
    // Logout email, sent while the token is still valid. Never let it
    // block or delay signing out for more than 3 seconds.
    if (session?.access_token) {
      await Promise.race([
        api.recordLogout(session.access_token).catch(() => {}),
        new Promise((resolve) => setTimeout(resolve, 3000)),
      ]);
    }
    verifiedUser.current = null;
    clearCache();
    await supabase.auth.signOut();
    setSession(null);
    setAuthorized(false);
  }

  if (checking) {
    return <div className="screen-loading"><div className="loader" />Checking admin access...</div>;
  }

  if (!session) return <Login />;

  if (!authorized) {
    return (
      <div className="screen-loading">
        <div className="access-card">
          <h2>Admin access denied</h2>
          <p>{authError || "This account is not authorized to access the CRM."}</p>
          <button className="primary-button" onClick={logout}>Sign out</button>
        </div>
      </div>
    );
  }

  return (
    <Layout session={session} onLogout={logout}>
      <Routes>
        <Route path="/" element={<Dashboard session={session} />} />
        <Route path="/leads" element={<Leads key="leads" session={session} />} />
        <Route path="/leads/:leadId" element={<LeadDetails session={session} />} />
        <Route path="/calls" element={<Leads key="calls" session={session} mode="calls" />} />
        <Route path="/followups" element={<Followups session={session} />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Layout>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <ProtectedApp />
    </BrowserRouter>
  );
}
