import { useState } from "react";
import { Smartphone, Eye, EyeOff, ArrowRight } from "lucide-react";
import { supabase } from "../lib/supabase";

export default function Login() {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  async function handleSubmit(event) {
    event.preventDefault();
    setError("");
    setLoading(true);

    const { error } = await supabase.auth.signInWithPassword({
      email: email.trim(),
      password,
    });

    if (error) setError(error.message);
    setLoading(false);
  }

  return (
    <main className="login-page">
      <section className="login-brand">
        <div className="brand-mark"><Smartphone size={27} /></div>
        <span className="brand-name">ARUDRA <b>MOBILES</b></span>
        <div className="brand-copy">
          <span className="eyebrow">CUSTOMER RELATIONSHIP MANAGEMENT</span>
          <h1>Every customer.<br />Every conversation.<br /><span>One place.</span></h1>
          <p>Manage leads, follow-ups and customer conversations from one workspace.</p>
        </div>
        <div className="brand-footer">ARUDRA MOBILES · ADMIN WORKSPACE</div>
      </section>

      <section className="login-form-side">
        <form className="login-card" onSubmit={handleSubmit}>
          <div className="mobile-brand">
            <div className="brand-mark"><Smartphone size={23} /></div>
            <b>ARUDRA MOBILES</b>
          </div>
          <span className="eyebrow">ADMIN ACCESS</span>
          <h2>Welcome back</h2>
          <p className="muted">Sign in to access your CRM workspace.</p>

          <label htmlFor="email">Email address</label>
          <input
            id="email"
            type="email"
            autoComplete="username"
            placeholder="admin@example.com"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
          />

          <label htmlFor="password">Password</label>
          <div className="password-field">
            <input
              id="password"
              type={showPassword ? "text" : "password"}
              autoComplete="current-password"
              placeholder="Enter your password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
            <button
              type="button"
              className="icon-button password-toggle"
              onClick={() => setShowPassword(!showPassword)}
              aria-label="Toggle password visibility"
            >
              {showPassword ? <EyeOff size={18} /> : <Eye size={18} />}
            </button>
          </div>

          {error && <div className="error-message">{error}</div>}

          <button className="primary-button login-button" disabled={loading}>
            {loading ? "Signing in..." : "Sign in"}
            {!loading && <ArrowRight size={17} />}
          </button>

          <p className="login-note">Authorized administrators only.</p>
        </form>
      </section>
    </main>
  );
}
