import React, { useState, useEffect } from 'react';
import { api, getStoredToken, setStoredUser } from './services/api';
import LoginScreen from './components/auth/LoginScreen';
import TopCommandBar from './components/layout/TopCommandBar';
import TechnicalSidebar from './components/layout/TechnicalSidebar';
import FieldDivisionDashboard from './components/dashboard/FieldDivisionDashboard';
import ReviewerWorkbenchDashboard from './components/dashboard/ReviewerWorkbenchDashboard';
import WebmasterConsole from './components/dashboard/WebmasterConsole';
import SupremeOperationsConsole from './components/dashboard/SupremeOperationsConsole';
import BridgeRegistry from './components/registries/BridgeRegistry';
import CulvertRegistry from './components/registries/CulvertRegistry';
import BridgeAcquisitionWorkspace from './components/bridge/BridgeAcquisitionWorkspace';
import CulvertAcquisitionWorkspace from './components/culvert/CulvertAcquisitionWorkspace';
import DesignPipelineDashboard from './components/pipeline/DesignPipelineDashboard';
import ReturnForCorrectionModal from './components/workflow/ReturnForCorrectionModal';

function parseDeepLinkLocation() {
  if (typeof window === 'undefined') return null;
  const path = window.location.pathname || '/';
  const params = new URLSearchParams(window.location.search || '');

  // Pattern 1: /acquisitions/bridge/:id or /acquisitions/culvert/:id
  const m = path.match(/^\/acquisitions\/(bridge|culvert)\/(\d+)\/?$/i);
  if (m) {
    return {
      type: m[1].toLowerCase(),
      id: parseInt(m[2], 10),
      code: null,
    };
  }

  // Pattern 2: /?type=bridge&id=1 or /?code=MIS-BRG-2026-00001
  const qType = (params.get('type') || '').toLowerCase();
  const qId = params.get('id');
  if ((qType === 'bridge' || qType === 'culvert') && qId && /^\d+$/.test(qId)) {
    return { type: qType, id: parseInt(qId, 10), code: null };
  }

  const qCode = (params.get('code') || '').trim();
  if (qCode) {
    const inferredType = qCode.toUpperCase().includes('CLV') ? 'culvert' : 'bridge';
    return { type: inferredType, id: null, code: qCode };
  }

  return null;
}

export default function App() {
  const [currentUser, setCurrentUser] = useState(null);
  const [activeView, setActiveView] = useState('dashboard');
  const [selectedAcquisitionId, setSelectedAcquisitionId] = useState(null);
  const [pendingDeepLink, setPendingDeepLink] = useState(() => parseDeepLinkLocation());
  const [returnModalItem, setReturnModalItem] = useState(null);
  const [initializing, setInitializing] = useState(true);
  const [isDesktop, setIsDesktop] = useState(() => {
    if (typeof window === 'undefined') return true;
    return window.matchMedia('(min-width: 1024px)').matches;
  });
  const [sidebarOpen, setSidebarOpen] = useState(() => {
    if (typeof window !== 'undefined' && !window.matchMedia('(min-width: 1024px)').matches) {
      return false;
    }
    return localStorage.getItem('rhd_sidebar_open') !== 'false';
  });
  const [backdropMode, setBackdropMode] = useState(() => {
    return localStorage.getItem('rhd_backdrop_mode') || 'gradient';
  });

  const toggleSidebar = () => {
    setSidebarOpen(prev => {
      const next = !prev;
      if (isDesktop) {
        localStorage.setItem('rhd_sidebar_open', String(next));
      }
      return next;
    });
  };

  const handleBackdropModeChange = (mode) => {
    setBackdropMode(mode);
    localStorage.setItem('rhd_backdrop_mode', mode);
  };

  useEffect(() => {
    const mq = window.matchMedia('(min-width: 1024px)');
    const handleViewportChange = (e) => {
      setIsDesktop(e.matches);
      if (!e.matches) {
        setSidebarOpen(false);
      } else {
        setSidebarOpen(localStorage.getItem('rhd_sidebar_open') !== 'false');
      }
    };
    mq.addEventListener('change', handleViewportChange);
    return () => mq.removeEventListener('change', handleViewportChange);
  }, []);

  useEffect(() => {
    initAuth();

    const handlePopState = () => {
      const target = parseDeepLinkLocation();
      if (target) {
        setPendingDeepLink(target);
      } else {
        setActiveView('dashboard');
        setSelectedAcquisitionId(null);
      }
    };
    window.addEventListener('popstate', handlePopState);

    // Ctrl+B Keyboard Shortcut to Toggle Sidebar, Escape to close mobile drawer
    const handleKeyDown = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'b') {
        e.preventDefault();
        toggleSidebar();
      } else if (e.key === 'Escape' && !window.matchMedia('(min-width: 1024px)').matches) {
        setSidebarOpen(false);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => {
      window.removeEventListener('popstate', handlePopState);
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, []);

  // Resolve any Webmap deep-link (/acquisitions/bridge/:id, /acquisitions/culvert/:id, or ?code=...) once signed in
  useEffect(() => {
    if (!currentUser || !pendingDeepLink) return;
    let cancelled = false;

    const applyDeepLink = async () => {
      const target = pendingDeepLink;
      setPendingDeepLink(null);

      if (target.id) {
        setSelectedAcquisitionId(target.id);
        setActiveView(target.type === 'culvert' ? 'edit_culvert' : 'edit_bridge');
        return;
      }

      if (target.code) {
        try {
          if (target.type === 'culvert') {
            const rows = await api.getCulverts({ search: target.code });
            const exact = (rows || []).find(r => (r.code || '').toUpperCase() === target.code.toUpperCase()) || (rows || [])[0];
            if (!cancelled && exact) {
              openCulvertWorkspace(exact.id);
              return;
            }
          }
          const rows = await api.getBridges({ search: target.code });
          const exact = (rows || []).find(r => (r.code || '').toUpperCase() === target.code.toUpperCase()) || (rows || [])[0];
          if (!cancelled && exact) {
            openBridgeWorkspace(exact.id);
          }
        } catch (err) {
          console.warn('Could not resolve deep-linked structure code:', err);
        }
      }
    };

    applyDeepLink();
    return () => { cancelled = true; };
  }, [currentUser, pendingDeepLink]);

  const initAuth = async () => {
    try {
      const token = getStoredToken();
      if (token) {
        const freshUser = await api.getCurrentUser();
        setStoredUser(freshUser);
        setCurrentUser(freshUser);
      } else {
        setCurrentUser(null);
      }
    } catch (err) {
      console.warn("Session validation failed; sign-in required:", err);
      api.logout();
      setCurrentUser(null);
    } finally {
      setInitializing(false);
    }
  };

  const syncBrowserUrl = (path) => {
    if (typeof window !== 'undefined' && window.location.pathname !== path) {
      window.history.pushState({}, '', path);
    }
  };

  const handleLoginSuccess = (user) => {
    setCurrentUser(user);
    if (!pendingDeepLink) {
      setActiveView('dashboard');
      setSelectedAcquisitionId(null);
    }
  };

  const handleLogout = () => {
    api.logout();
    setCurrentUser(null);
    setActiveView('dashboard');
    setSelectedAcquisitionId(null);
    syncBrowserUrl('/');
  };

  const openBridgeWorkspace = (id = null) => {
    setSelectedAcquisitionId(id);
    setActiveView(id ? 'edit_bridge' : 'new_bridge');
    syncBrowserUrl(id ? `/acquisitions/bridge/${id}` : '/');
  };

  const openCulvertWorkspace = (id = null) => {
    setSelectedAcquisitionId(id);
    setActiveView(id ? 'edit_culvert' : 'new_culvert');
    syncBrowserUrl(id ? `/acquisitions/culvert/${id}` : '/');
  };

  // Render Role-Appropriate Dashboard
  const renderDashboard = () => {
    const role = currentUser?.role || 'FIELD_SAE';

    if (role === 'SUPREME') {
      return <SupremeOperationsConsole currentUser={currentUser} />;
    }
    if (role === 'WEBMASTER') {
      return <WebmasterConsole currentUser={currentUser} />;
    }
    if (['BDD_EE', 'BDD_SDE'].includes(role)) {
      return (
        <ReviewerWorkbenchDashboard
          currentUser={currentUser}
          onOpenBridge={openBridgeWorkspace}
          onOpenCulvert={openCulvertWorkspace}
          onOpenReturnModal={item => setReturnModalItem(item)}
        />
      );
    }
    // Default: Field Division (SAE / SDE / EE)
    return (
      <FieldDivisionDashboard
        currentUser={currentUser}
        onOpenBridge={openBridgeWorkspace}
        onOpenCulvert={openCulvertWorkspace}
        onNewBridge={() => openBridgeWorkspace(null)}
        onNewCulvert={() => openCulvertWorkspace(null)}
      />
    );
  };

  if (initializing) {
    return (
      <div className="min-h-screen bg-slate-100 flex flex-col items-center justify-center p-6 text-slate-700">
        <div className="w-16 h-16 bg-white border border-slate-300 p-1 flex items-center justify-center mb-4">
          <img 
            src="/RHD_Logo.png" 
            alt="RHD Logo" 
            className="w-full h-full object-contain"
            onError={(e) => { e.currentTarget.src = '/RHD_Logo.png'; }}
          />
        </div>
        <div className="text-lg font-bold text-slate-900" style={{ fontFamily: 'var(--font-display)' }}>
          RHD DESC
        </div>
        <div className="text-xs text-slate-600 mt-1 font-semibold" style={{ fontFamily: 'var(--font-subhead)' }}>
          Data Exchange System for Coordination • Initializing Workspace...
        </div>
      </div>
    );
  }

  if (!currentUser) {
    return <LoginScreen onLoginSuccess={handleLoginSuccess} />;
  }

  return (
    <div 
      className="min-h-screen flex flex-col text-[#00225a] font-sans relative overflow-x-hidden"
    >
      {/* Background Image Under Whitish Thin Layer & Refined Engineering Gradient */}
      <div className="ambient-canvas-wrapper">
        <div className="ambient-photo-base" />
        <div className="ambient-veil" />
        <div className="ambient-gradient-base" />
        <div className="ambient-orb ambient-orb-1" />
        <div className="ambient-orb ambient-orb-2" />
        <div className="ambient-orb ambient-orb-3" />
      </div>

      {/* Top Precision Command Bar with Sidebar & Backdrop Toggles */}
      <TopCommandBar
        currentUser={currentUser}
        onLogout={handleLogout}
        sidebarOpen={sidebarOpen}
        onToggleSidebar={toggleSidebar}
        backdropMode={backdropMode}
        onBackdropModeChange={handleBackdropModeChange}
      />

      {/* Main Workspace Frame */}
      <div className="flex-1 flex overflow-hidden relative z-10 min-h-0">
        {/* Mobile / Tablet Slide-Over Backdrop Scrim */}
        {!isDesktop && sidebarOpen && (
          <div
            className="fixed inset-0 top-16 bg-[#112047]/35 backdrop-blur-[2px] z-30 lg:hidden transition-opacity duration-200"
            onClick={() => setSidebarOpen(false)}
            aria-hidden="true"
          />
        )}

        {/* Responsive Technical Sidebar: Drawer on <1024px, Collapsible Push Rail on >=1024px */}
        <div
          className={`transition-all duration-300 ease-[cubic-bezier(0.16,1,0.3,1)] shrink-0 overflow-hidden flex flex-col ${
            isDesktop
              ? `relative z-20 ${sidebarOpen ? 'w-64 opacity-100' : 'w-0 opacity-0 pointer-events-none'}`
              : `fixed top-16 bottom-0 left-0 z-40 w-[min(17.5rem,85vw)] shadow-2xl ${
                  sidebarOpen ? 'translate-x-0 opacity-100' : '-translate-x-full opacity-0 pointer-events-none'
                }`
          }`}
        >
          <TechnicalSidebar
            activeView={activeView}
            setActiveView={view => {
              setActiveView(view);
              if (view === 'new_bridge') openBridgeWorkspace(null);
              else if (view === 'new_culvert') openCulvertWorkspace(null);
              else syncBrowserUrl('/');
              if (!isDesktop) setSidebarOpen(false);
            }}
            currentUser={currentUser}
            onClose={toggleSidebar}
          />
        </div>

        {/* Content Pane (Container Query Root for Sidebar Open/Close Adaptation) */}
        <main
          className="main-stage-container flex-1 min-w-0 overflow-y-auto px-3 py-4 sm:px-5 sm:py-5 lg:px-6 lg:py-6 xl:px-8"
          data-sidebar={sidebarOpen && isDesktop ? 'open' : 'closed'}
        >
          <div className="max-w-[1440px] mx-auto view-appear" key={activeView}>
            {activeView === 'dashboard' && renderDashboard()}
            {activeView === 'bridges' && (
              <BridgeRegistry
                onOpenBridge={openBridgeWorkspace}
                onNewBridge={() => openBridgeWorkspace(null)}
              />
            )}
            {activeView === 'culverts' && (
              <CulvertRegistry
                onOpenCulvert={openCulvertWorkspace}
                onNewCulvert={() => openCulvertWorkspace(null)}
              />
            )}
            {activeView === 'pipeline' && (
              <DesignPipelineDashboard
                currentUser={currentUser}
                onOpenBridge={openBridgeWorkspace}
                onOpenCulvert={openCulvertWorkspace}
              />
            )}
            {(activeView === 'new_bridge' || activeView === 'edit_bridge') && (
              <BridgeAcquisitionWorkspace
                acquisitionId={selectedAcquisitionId}
                currentUser={currentUser}
                onBack={() => {
                  setActiveView('bridges');
                  syncBrowserUrl('/');
                }}
                onSaved={newId => {
                  setSelectedAcquisitionId(newId);
                  setActiveView('edit_bridge');
                  syncBrowserUrl(`/acquisitions/bridge/${newId}`);
                }}
              />
            )}
            {(activeView === 'new_culvert' || activeView === 'edit_culvert') && (
              <CulvertAcquisitionWorkspace
                acquisitionId={selectedAcquisitionId}
                currentUser={currentUser}
                onBack={() => {
                  setActiveView('culverts');
                  syncBrowserUrl('/');
                }}
                onSaved={newId => {
                  setSelectedAcquisitionId(newId);
                  setActiveView('edit_culvert');
                  syncBrowserUrl(`/acquisitions/culvert/${newId}`);
                }}
              />
            )}
            {activeView === 'webmaster' && <WebmasterConsole currentUser={currentUser} />}
            {activeView === 'supreme' && <SupremeOperationsConsole currentUser={currentUser} />}
          </div>
        </main>
      </div>

      {/* Global Return for Correction Modal */}
      {returnModalItem && (
        <ReturnForCorrectionModal
          item={returnModalItem}
          onClose={() => setReturnModalItem(null)}
          onSuccess={() => {
            setActiveView('dashboard');
          }}
        />
      )}
    </div>
  );
}
