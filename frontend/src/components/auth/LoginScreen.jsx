import React, { useState } from 'react';
import { Lock, User, Eye, EyeOff, LogIn, AlertCircle, ShieldCheck } from 'lucide-react';
import { api } from '../../services/api';

export default function LoginScreen({ onLoginSuccess }) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');
    const trimmedUser = username.trim();
    if (!trimmedUser || !password) {
      setError('Please enter both username and password.');
      return;
    }

    try {
      setLoading(true);
      const res = await api.login(trimmedUser, password);
      if (onLoginSuccess) {
        onLoginSuccess(res.user);
      }
    } catch (err) {
      setError(err.message || 'Authentication failed. Please check your credentials.');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen flex flex-col items-center justify-center px-4 py-8 relative overflow-hidden bg-[#e7f0f5] text-[#112047]">
      {/* Subtle Architectural Canvas Background */}
      <div className="ambient-canvas-wrapper">
        <div className="ambient-photo-base" />
        <div className="ambient-veil" />
        <div className="ambient-gradient-base" />
      </div>

      <div className="relative z-10 w-full max-w-md bg-white/90 backdrop-blur-xl border border-[#cadbe7] rounded-xl shadow-[0_24px_56px_-12px_rgba(17,32,71,0.18)] overflow-hidden">
        {/* Institutional Header Band */}
        <div className="px-6 pt-7 pb-5 border-b border-[#cadbe7]/80 bg-[#f8fafc]/90">
          <div className="flex items-center gap-3.5">
            <div className="w-12 h-12 flex items-center justify-center shrink-0">
              <img
                src="/RHD_Logo_512.png"
                alt="RHD Emblem"
                className="w-full h-full object-contain"
                onError={(e) => {
                  e.currentTarget.src = '/RHD_Logo.png';
                }}
              />
            </div>
            <div className="min-w-0">
              <h1
                className="text-xl font-extrabold tracking-tight text-[#112047] leading-tight"
                style={{ fontFamily: 'var(--font-display)' }}
              >
                RHD DESC
              </h1>
              <p
                className="text-xs font-bold text-[#1c508c] leading-snug"
                style={{ fontFamily: 'var(--font-subhead)' }}
              >
                Data Exchange System for Coordination
              </p>
              <p className="text-[11px] text-[#536b82] mt-0.5">
                Bridge Design Circle • Roads &amp; Highways Department
              </p>
            </div>
          </div>
        </div>

        {/* Sign-In Form */}
        <form onSubmit={handleSubmit} className="p-6 space-y-4">
          <div className="flex items-center gap-2 text-xs font-bold text-[#112047] uppercase tracking-wider">
            <ShieldCheck className="w-4 h-4 text-[#1c508c]" />
            <span>Authorized Officer Sign-In</span>
          </div>

          {error && (
            <div
              role="alert"
              className="flex items-start gap-2 p-3 rounded-md bg-rose-50 border border-rose-300 text-rose-800 text-xs font-medium"
            >
              <AlertCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          <div className="space-y-1.5">
            <label
              htmlFor="rhd-login-username"
              className="block text-xs font-bold text-[#112047]"
            >
              Username
            </label>
            <div className="relative">
              <User className="w-4 h-4 text-[#536b82] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
              <input
                id="rhd-login-username"
                type="text"
                autoComplete="username"
                autoFocus
                required
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                placeholder="e.g. ee_bdd1, sde_bdd1, ee_comilla, sde1_comilla"
                className="eng-input w-full !pl-9 font-mono text-sm"
              />
            </div>
          </div>

          <div className="space-y-1.5">
            <label
              htmlFor="rhd-login-password"
              className="block text-xs font-bold text-[#112047]"
            >
              Password
            </label>
            <div className="relative">
              <Lock className="w-4 h-4 text-[#536b82] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
              <input
                id="rhd-login-password"
                type={showPassword ? 'text' : 'password'}
                autoComplete="current-password"
                required
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Enter your password"
                className="eng-input w-full !pl-9 !pr-10 text-sm"
              />
              <button
                type="button"
                onClick={() => setShowPassword((prev) => !prev)}
                className="absolute right-2.5 top-1/2 -translate-y-1/2 p-1 text-[#536b82] hover:text-[#112047] cursor-pointer"
                aria-label={showPassword ? 'Hide password' : 'Show password'}
              >
                {showPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
              </button>
            </div>
          </div>

          <button
            type="submit"
            disabled={loading}
            className="w-full py-2.5 px-4 rounded-md bg-[#1c508c] hover:bg-[#112047] disabled:opacity-60 text-white font-bold text-sm flex items-center justify-center gap-2 transition-colors cursor-pointer shadow-sm"
          >
            <LogIn className="w-4 h-4" />
            <span>{loading ? 'Authenticating...' : 'Sign In'}</span>
          </button>

          <p className="text-[11px] text-[#536b82] leading-relaxed pt-2 border-t border-[#cadbe7]/70">
            Credentials are issued by the Bridge Management Wing / Webmaster. If you have forgotten your password, contact your Supreme or Webmaster governance officer to reset it.
          </p>
        </form>
      </div>

      <footer className="relative z-10 mt-5 text-[11px] text-[#536b82] text-center">
        Government of the People&apos;s Republic of Bangladesh • Ministry of Road Transport and Bridges
      </footer>
    </div>
  );
}
