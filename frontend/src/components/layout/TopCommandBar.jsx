import React, { useState, useEffect, useRef } from 'react';
import {
  ChevronDown,
  Globe,
  PanelLeftClose,
  PanelLeftOpen,
  User,
  KeyRound,
  LogOut,
  Mail,
  MapPin,
  Building2,
  ShieldCheck,
  Clock,
  CheckCircle2,
  XCircle
} from 'lucide-react';
import { api } from '../../services/api';

const ROLE_LABELS = {
  SUPREME: 'Supreme Authority',
  WEBMASTER: 'Central Webmaster',
  BMW_ACE: 'Bridge Management ACE',
  BDC_SE: 'Bridge Design Circle SE',
  BDD_EE: 'Bridge Design Division EE',
  BDD_SDE: 'Bridge Design SDE',
  FIELD_ACE: 'Zone ACE',
  FIELD_SE: 'Circle SE',
  FIELD_EE: 'Division EE',
  FIELD_SDE: 'Sub-Divisional Engineer',
  FIELD_SAE: 'Sub-Assistant Engineer',
};

export default function TopCommandBar({
  currentUser,
  onLogout,
  sidebarOpen,
  onToggleSidebar
}) {
  const [menuOpen, setMenuOpen] = useState(false);
  const [showPwdForm, setShowPwdForm] = useState(false);
  const [myRequests, setMyRequests] = useState([]);
  const [pwdForm, setPwdForm] = useState({
    currentPassword: '',
    newPassword: '',
    confirmPassword: '',
    reason: ''
  });
  const [submittingPwd, setSubmittingPwd] = useState(false);
  const [pwdFeedback, setPwdFeedback] = useState(null);
  const dropdownRef = useRef(null);

  useEffect(() => {
    if (!menuOpen) return;

    const handleClickOutside = (event) => {
      if (dropdownRef.current && !dropdownRef.current.contains(event.target)) {
        setMenuOpen(false);
      }
    };

    const handleKeyDown = (event) => {
      if (event.key === 'Escape') {
        setMenuOpen(false);
      }
    };

    document.addEventListener('mousedown', handleClickOutside);
    document.addEventListener('touchstart', handleClickOutside);
    window.addEventListener('keydown', handleKeyDown);

    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
      document.removeEventListener('touchstart', handleClickOutside);
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, [menuOpen]);

  useEffect(() => {
    if (menuOpen && currentUser) {
      api.getMyPasswordChangeRequests()
        .then((rows) => setMyRequests(rows || []))
        .catch(() => {});
    }
  }, [menuOpen, currentUser]);

  const handlePasswordSubmit = async (e) => {
    e.preventDefault();
    setPwdFeedback(null);

    if (pwdForm.newPassword.length < 8) {
      setPwdFeedback({ type: 'error', text: 'New password must be at least 8 characters.' });
      return;
    }
    if (pwdForm.newPassword !== pwdForm.confirmPassword) {
      setPwdFeedback({ type: 'error', text: 'New password and confirmation do not match.' });
      return;
    }

    try {
      setSubmittingPwd(true);
      const res = await api.submitPasswordChangeRequest(
        pwdForm.currentPassword,
        pwdForm.newPassword,
        pwdForm.reason
      );
      setPwdFeedback({ type: 'success', text: res.message });
      setPwdForm({ currentPassword: '', newPassword: '', confirmPassword: '', reason: '' });
      const rows = await api.getMyPasswordChangeRequests().catch(() => []);
      setMyRequests(rows || []);
    } catch (err) {
      setPwdFeedback({ type: 'error', text: err.message || 'Could not submit password change.' });
    } finally {
      setSubmittingPwd(false);
    }
  };

  const isGovernance = ['SUPREME', 'WEBMASTER'].includes(currentUser?.role);
  const latestRequest = myRequests[0] || null;
  const roleLabel = ROLE_LABELS[currentUser?.role] || currentUser?.role || 'Officer';

  return (
    <header className="glass-header !shadow-none !border-none h-16 px-3 sm:px-5 lg:px-6 flex items-center justify-between gap-2 select-none z-30 sticky top-0 bg-white/85 backdrop-blur-md border-b border-[#cadbe7]/70">
      {/* Brand & System Title with Authentic RHD Logo */}
      <div className="flex items-center space-x-2 sm:space-x-3 min-w-0">
        {onToggleSidebar && (
          <button
            onClick={onToggleSidebar}
            className="p-2 min-w-[40px] min-h-[40px] rounded-full bg-white/80 hover:bg-white text-[#112047] border border-[#cadbe7] shadow-xs hover:shadow-sm transition-all cursor-pointer flex items-center justify-center shrink-0"
            title={sidebarOpen ? 'Hide navigation sidebar (Ctrl+B)' : 'Open navigation sidebar (Ctrl+B)'}
            aria-label="Toggle Sidebar"
            aria-expanded={sidebarOpen}
          >
            {sidebarOpen ? <PanelLeftClose className="w-4 h-4" /> : <PanelLeftOpen className="w-4 h-4" />}
          </button>
        )}

        <div className="relative w-8 h-8 sm:w-9 sm:h-9 flex items-center justify-center p-0.5 shrink-0">
          <img
            src="/RHD_Logo_512.png"
            alt="RHD Logo"
            className="w-full h-full object-contain drop-shadow-2xs"
            onError={(e) => {
              e.currentTarget.src = '/RHD_Logo.png';
            }}
          />
        </div>
        <div className="flex flex-col min-w-0">
          <div className="flex items-center space-x-2">
            <span
              className="font-extrabold text-base sm:text-lg tracking-tight text-[#112047] whitespace-nowrap"
              style={{ fontFamily: 'var(--font-display)' }}
            >
              RHD DESC
            </span>
            <span className="text-[#cadbe7] hidden sm:inline">|</span>
            <span
              className="text-xs text-[#1c508c] font-extrabold px-1.5 py-0.5 tracking-wider hidden sm:inline truncate"
              style={{ fontFamily: 'var(--font-subhead)' }}
            >
              Data Exchange System for Coordination
            </span>
          </div>
          <span className="text-[10.5px] text-[#536b82] font-medium hidden md:inline truncate">
            Bridge Design Circle • Roads and Highways Department
          </span>
        </div>
      </div>

      {/* Right Command Utilities */}
      <div className="flex items-center space-x-1.5 sm:space-x-3 text-xs shrink-0">
        {/* Live Webmap Portal External Button */}
        <a
          href="https://webmap.rhdbridge.com"
          target="_blank"
          rel="noopener noreferrer"
          className="btn-festive-blue text-xs font-semibold px-2.5 sm:px-3 py-1.5 min-h-[38px]"
          title="Open national GIS webmap portal in new tab"
          aria-label="Open national GIS webmap portal"
        >
          <Globe className="w-3.5 h-3.5 shrink-0" />
          <span className="hidden sm:inline">Webmap</span>
        </a>

        {/* Officer Profile Details Popover */}
        <div className="relative" ref={dropdownRef}>
          <button
            type="button"
            onClick={() => {
              setMenuOpen(!menuOpen);
              setPwdFeedback(null);
            }}
            className="flex items-center space-x-1.5 sm:space-x-2.5 px-2.5 sm:px-3 py-1.5 min-h-[38px] rounded-xs bg-white/90 hover:bg-white text-[#112047] border border-[#cadbe7] transition-all cursor-pointer shadow-xs hover:shadow-sm"
            aria-expanded={menuOpen}
            aria-label="Account profile details"
          >
            <User className="w-3.5 h-3.5 text-[#1c508c] shrink-0" />
            <div className="flex flex-col text-right min-w-0">
              <span
                className="font-bold text-xs truncate max-w-[110px] sm:max-w-[190px] md:max-w-[240px]"
                style={{ fontFamily: 'var(--font-body)' }}
              >
                {currentUser?.full_name || currentUser?.username || 'Officer'}
              </span>
            </div>
            <ChevronDown
              className={`w-3.5 h-3.5 text-[#1c508c] shrink-0 transition-transform duration-200 ${
                menuOpen ? 'rotate-180' : ''
              }`}
            />
          </button>

          {menuOpen && (
            <div
              className="absolute right-0 top-full mt-2 w-[min(23rem,calc(100vw-1.5rem))] sm:w-96 bg-white/95 backdrop-blur-3xl border border-[#cadbe7] rounded-xl p-4 z-50 dropdown-appear select-auto space-y-3.5"
              style={{
                boxShadow:
                  '0 24px 56px -12px rgba(17, 32, 71, 0.22), 0 10px 24px -6px rgba(17, 32, 71, 0.12), inset 0 1.5px 2px 0 rgba(255, 255, 255, 0.95)'
              }}
            >
              {/* Profile Identity Header */}
              <div className="flex items-start justify-between gap-2 pb-3 border-b border-[#cadbe7]/80">
                <div className="flex items-start gap-3 min-w-0">
                  <div
                    className="w-10 h-10 rounded-lg bg-[#112047] text-white flex items-center justify-center font-extrabold text-sm shrink-0"
                    style={{ fontFamily: 'var(--font-display)' }}
                  >
                    {(currentUser?.full_name || currentUser?.username || 'RH').substring(0, 2).toUpperCase()}
                  </div>
                  <div className="min-w-0">
                    <div
                      className="text-sm font-extrabold text-[#112047] leading-snug truncate"
                      style={{ fontFamily: 'var(--font-subhead)' }}
                    >
                      {currentUser?.full_name || currentUser?.username}
                    </div>
                    <div className="text-[11px] font-mono text-[#1c508c] font-semibold">
                      @{currentUser?.username}
                    </div>
                    <span className="inline-flex items-center gap-1 mt-1 px-2 py-0.5 rounded-xs text-[10px] font-bold uppercase tracking-wider bg-[#e7f0f5] text-[#112047] border border-[#3699c2]/40">
                      <ShieldCheck className="w-3 h-3 text-[#1c508c]" />
                      {roleLabel} ({currentUser?.role})
                    </span>
                  </div>
                </div>
              </div>

              {/* Official Details */}
              <div className="space-y-1.5 text-xs text-[#112047]">
                {currentUser?.designation && (
                  <div className="flex items-start gap-2">
                    <Building2 className="w-3.5 h-3.5 text-[#3699c2] shrink-0 mt-0.5" />
                    <span className="text-slate-700 leading-snug">{currentUser.designation}</span>
                  </div>
                )}
                {currentUser?.email && (
                  <div className="flex items-center gap-2">
                    <Mail className="w-3.5 h-3.5 text-[#3699c2] shrink-0" />
                    <span className="font-mono text-[11px] text-slate-600 truncate">{currentUser.email}</span>
                  </div>
                )}
                {(currentUser?.office_zone_name || currentUser?.office_circle_name || currentUser?.office_division_name) && (
                  <div className="flex items-start gap-2">
                    <MapPin className="w-3.5 h-3.5 text-[#3699c2] shrink-0 mt-0.5" />
                    <span className="text-[11px] text-slate-700 leading-snug">
                      {[currentUser.office_zone_name, currentUser.office_circle_name, currentUser.office_division_name]
                        .filter(Boolean)
                        .join(' › ')}
                    </span>
                  </div>
                )}
              </div>

              {/* Latest Password Change Request Status */}
              {latestRequest && (
                <div
                  className={`px-3 py-2 rounded-md text-[11px] border flex items-start gap-2 ${
                    latestRequest.status === 'PENDING'
                      ? 'bg-amber-50 border-amber-300 text-amber-900'
                      : latestRequest.status === 'APPROVED'
                      ? 'bg-emerald-50 border-emerald-300 text-emerald-900'
                      : 'bg-rose-50 border-rose-300 text-rose-900'
                  }`}
                >
                  {latestRequest.status === 'PENDING' ? (
                    <Clock className="w-3.5 h-3.5 text-amber-700 shrink-0 mt-0.5" />
                  ) : latestRequest.status === 'APPROVED' ? (
                    <CheckCircle2 className="w-3.5 h-3.5 text-emerald-700 shrink-0 mt-0.5" />
                  ) : (
                    <XCircle className="w-3.5 h-3.5 text-rose-700 shrink-0 mt-0.5" />
                  )}
                  <div className="min-w-0">
                    <div className="font-bold">
                      Password Change Request: {latestRequest.status}
                    </div>
                    {latestRequest.status === 'PENDING' ? (
                      <div className="opacity-85">Awaiting approval by Supreme or Webmaster authority.</div>
                    ) : (
                      latestRequest.review_note && <div className="opacity-85">{latestRequest.review_note}</div>
                    )}
                  </div>
                </div>
              )}

              {/* Change Password Section */}
              <div className="pt-2.5 border-t border-[#cadbe7]/80 space-y-2.5">
                <button
                  type="button"
                  onClick={() => {
                    setShowPwdForm((prev) => !prev);
                    setPwdFeedback(null);
                  }}
                  className="w-full py-2 px-3 rounded-md bg-[#e7f0f5] hover:bg-[#dce9f2] text-[#112047] font-bold text-xs flex items-center justify-between transition-colors cursor-pointer"
                >
                  <span className="flex items-center gap-2">
                    <KeyRound className="w-3.5 h-3.5 text-[#1c508c]" />
                    <span>{isGovernance ? 'Change My Password' : 'Request Password Change'}</span>
                  </span>
                  <ChevronDown
                    className={`w-3.5 h-3.5 text-[#1c508c] transition-transform ${showPwdForm ? 'rotate-180' : ''}`}
                  />
                </button>

                {showPwdForm && (
                  <form onSubmit={handlePasswordSubmit} className="space-y-2 pt-1">
                    {pwdFeedback && (
                      <div
                        className={`p-2 rounded text-[11px] font-medium border ${
                          pwdFeedback.type === 'success'
                            ? 'bg-emerald-50 border-emerald-300 text-emerald-800'
                            : 'bg-rose-50 border-rose-300 text-rose-800'
                        }`}
                      >
                        {pwdFeedback.text}
                      </div>
                    )}
                    <input
                      type="password"
                      required
                      autoComplete="current-password"
                      placeholder="Current password"
                      value={pwdForm.currentPassword}
                      onChange={(e) => setPwdForm({ ...pwdForm, currentPassword: e.target.value })}
                      className="eng-input w-full text-xs"
                    />
                    <input
                      type="password"
                      required
                      minLength={8}
                      autoComplete="new-password"
                      placeholder="New password (min. 8 characters)"
                      value={pwdForm.newPassword}
                      onChange={(e) => setPwdForm({ ...pwdForm, newPassword: e.target.value })}
                      className="eng-input w-full text-xs"
                    />
                    <input
                      type="password"
                      required
                      minLength={8}
                      autoComplete="new-password"
                      placeholder="Confirm new password"
                      value={pwdForm.confirmPassword}
                      onChange={(e) => setPwdForm({ ...pwdForm, confirmPassword: e.target.value })}
                      className="eng-input w-full text-xs"
                    />
                    {!isGovernance && (
                      <input
                        type="text"
                        placeholder="Reason (optional, e.g. periodic rotation)"
                        value={pwdForm.reason}
                        onChange={(e) => setPwdForm({ ...pwdForm, reason: e.target.value })}
                        className="eng-input w-full text-xs"
                      />
                    )}
                    <button
                      type="submit"
                      disabled={submittingPwd}
                      className="w-full py-2 px-3 rounded-md bg-[#1c508c] hover:bg-[#112047] disabled:opacity-60 text-white font-bold text-xs transition-colors cursor-pointer"
                    >
                      {submittingPwd
                        ? 'Submitting...'
                        : isGovernance
                        ? 'Update Password Now'
                        : 'Submit for Approval'}
                    </button>
                  </form>
                )}
              </div>

              {/* Sign Out Action */}
              <div className="pt-2 border-t border-[#cadbe7]/80">
                <button
                  type="button"
                  onClick={() => {
                    setMenuOpen(false);
                    if (onLogout) onLogout();
                  }}
                  className="w-full py-2 px-3 rounded-md bg-rose-50 hover:bg-rose-100 text-rose-800 border border-rose-200 font-bold text-xs flex items-center justify-center gap-2 transition-colors cursor-pointer"
                >
                  <LogOut className="w-3.5 h-3.5" />
                  <span>Sign Out</span>
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </header>
  );
}
