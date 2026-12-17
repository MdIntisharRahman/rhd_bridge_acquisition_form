import React, { useState, useEffect, useRef, useCallback } from 'react';
import { RefreshCw, ExternalLink, Download, CheckCircle, AlertTriangle, Clock } from 'lucide-react';
import { api } from '../../services/api';
import './RhdWebmapBorelogForm.css';

function synthesizeLegacyGeoJson(log, fallbackMeta) {
  let strata = [];
  let spt = [];
  let lab = {};
  try { strata = log.strata_json ? JSON.parse(log.strata_json) : []; } catch (_) {}
  try { spt = log.spt_json ? JSON.parse(log.spt_json) : []; } catch (_) {}
  try { lab = log.lab_json ? JSON.parse(log.lab_json) : {}; } catch (_) {}

  const mappedStrata = strata.map(s => ({
    top_m: s.top_m !== undefined ? s.top_m : s.top,
    bottom_m: s.bottom_m !== undefined ? s.bottom_m : s.bottom,
    class: s.class || s.uscs_class || '',
    description: s.description || ''
  }));

  const mappedSpt = spt.map(s => ({
    depth_m: s.depth_m !== undefined ? s.depth_m : s.depth,
    blows_0_150: s.blows_0_150 !== undefined ? s.blows_0_150 : s.b150,
    blows_150_300: s.blows_150_300 !== undefined ? s.blows_150_300 : s.b300,
    blows_300_450: s.blows_300_450 !== undefined ? s.blows_300_450 : s.b450,
    n_value: s.n_value
  }));

  const maxDepth = mappedStrata.reduce((mx, s) => Math.max(mx, parseFloat(s.bottom_m) || 0), 0);

  return {
    type: 'Feature',
    geometry: {
      type: 'Point',
      coordinates: [log.lat || 0, log.lng || 0]
    },
    properties: {
      borelog_name: log.borehole_uid || fallbackMeta.borelog_name,
      uid: log.borehole_uid,
      client: fallbackMeta.client,
      project: fallbackMeta.project,
      location: fallbackMeta.location,
      rl_m: log.ground_bed_rl,
      depth_m: maxDepth || undefined,
      water_table_m: log.water_table_depth,
      comments: log.remarks || '',
      strata: mappedStrata,
      spt_data: mappedSpt,
      atterberg_test_data: lab.atterberg_test_data || [],
      grain_size_analysis_data: lab.grain_size_analysis_data || [],
      cpt_data: lab.cpt_data || [],
      direct_shear_test_data: lab.direct_shear_test_data || [],
      consolidation_test_data: lab.consolidation_test_data || [],
      triaxial_test_data: lab.triaxial_test_data || []
    }
  };
}

export default function RhdWebmapBorelogForm({
  structureCode,
  structureName = '',
  roadName = '',
  divisionName = '',
  locationLatLng = '',
  chainageText = '',
  workflowStatus = '',
  acquisitionType,
  acquisitionId,
  totalBoreholes = 0,
  onBoreholeCountChange,
  readOnly = false
}) {
  const [bhCount, setBhCount] = useState(totalBoreholes || 0);
  const [activeBhIndex, setActiveBhIndex] = useState(1);
  const [boreholeData, setBoreholeData] = useState({});
  const [iframeReady, setIframeReady] = useState(false);
  const [iframeHeight, setIframeHeight] = useState(1250);
  const [retrying, setRetrying] = useState(false);
  const [msg, setMsg] = useState(null);

  const iframeRef = useRef(null);
  const activeBhRef = useRef(activeBhIndex);
  activeBhRef.current = activeBhIndex;

  useEffect(() => {
    if (typeof totalBoreholes === 'number' && totalBoreholes > bhCount) {
      setBhCount(totalBoreholes);
    }
  }, [totalBoreholes]);

  const loadBoreholes = useCallback(async () => {
    if (!acquisitionId) return;
    try {
      const logs = await api.getBorelogs(acquisitionType, acquisitionId);
      const dataMap = {};
      logs.forEach(l => {
        let parsedCanonical = null;
        if (l.canonical_geojson) {
          try { parsedCanonical = JSON.parse(l.canonical_geojson); } catch (_) {}
        }
        dataMap[l.borehole_no] = { ...l, parsedCanonical };
      });
      setBoreholeData(dataMap);
      if (logs.length > 0) {
        const maxNo = Math.max(...logs.map(l => l.borehole_no || 0), logs.length);
        setBhCount(prev => {
          const next = Math.max(prev, maxNo);
          if (next !== prev && onBoreholeCountChange) onBoreholeCountChange(next);
          return next;
        });
      }
    } catch (err) {
      console.error('Error loading borehole logs:', err);
    }
  }, [acquisitionId, acquisitionType, onBoreholeCountChange]);

  useEffect(() => {
    loadBoreholes();
  }, [loadBoreholes]);

  const buildPrefillForIndex = useCallback((bhNo) => {
    const numStr = bhNo < 10 ? `0${bhNo}` : `${bhNo}`;
    const projectParts = [structureName, roadName].filter(Boolean);
    const locParts = [divisionName, chainageText].filter(Boolean);
    return {
      borelog_name: `${structureCode || 'RHD-STR'}-BH-${numStr}`,
      client: 'Roads and Highways Department (RHD)',
      project: projectParts.join(' — ') || structureCode || '',
      location: locParts.join(', ') || '',
      coordinates: locationLatLng || ''
    };
  }, [structureCode, structureName, roadName, divisionName, locationLatLng, chainageText]);

  const pushStateToIframe = useCallback((bhNo) => {
    const win = iframeRef.current && iframeRef.current.contentWindow;
    if (!win) return;

    const prefill = buildPrefillForIndex(bhNo);
    const existing = boreholeData[bhNo];
    let existingGeoJson = null;
    if (existing) {
      existingGeoJson = existing.parsedCanonical || synthesizeLegacyGeoJson(existing, prefill);
    }

    win.postMessage({
      type: 'DESC_BORELOG_INIT',
      boreholeNo: bhNo,
      prefill,
      existingGeoJson,
      readOnly: Boolean(readOnly)
    }, '*');
  }, [boreholeData, buildPrefillForIndex, readOnly]);

  // Re-push active borehole state whenever selection, loaded data, or readOnly changes
  useEffect(() => {
    if (iframeReady && bhCount > 0) {
      pushStateToIframe(activeBhIndex);
    }
  }, [iframeReady, activeBhIndex, bhCount, pushStateToIframe]);

  // Listen to postMessage events from Webmap's embedded borelog-entry.html
  useEffect(() => {
    const handleMessage = async (event) => {
      const origin = event.origin || '';
      const isAllowed =
        /^https?:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/i.test(origin) ||
        /^https:\/\/([a-z0-9-]+\.)?rhdbridge\.com$/i.test(origin);
      if (!isAllowed) return;

      const data = event.data;
      if (!data || typeof data !== 'object') return;

      if (data.type === 'DESC_BORELOG_READY') {
        setIframeReady(true);
      } else if (data.type === 'DESC_BORELOG_HEIGHT' && typeof data.height === 'number') {
        setIframeHeight(Math.max(700, Math.min(data.height + 24, 6000)));
      } else if (data.type === 'DESC_BORELOG_SUBMIT') {
        const targetBhNo = activeBhRef.current;
        const win = iframeRef.current && iframeRef.current.contentWindow;

        if (!acquisitionId) {
          const errMsg = 'Please save the acquisition draft first before submitting borehole logs.';
          setMsg({ type: 'error', text: errMsg });
          if (win) win.postMessage({ type: 'DESC_BORELOG_SAVE_RESULT', ok: false, error: errMsg }, '*');
          return;
        }

        try {
          const saved = await api.submitCanonicalBorelog(
            acquisitionType,
            acquisitionId,
            targetBhNo,
            data.payload,
            chainageText || null
          );

          const syncStatus = saved.webmap_sync_status || 'PENDING';
          const statusLabel =
            syncStatus === 'PUBLISHED'
              ? `BH-${targetBhNo} saved in RHD DESC & published to Webmap (Appended Borelogs)!`
              : syncStatus === 'STAGED'
              ? `BH-${targetBhNo} saved in RHD DESC & staged in Webmap (Awaiting Borelogs — auto-publishes on BDD transmission)!`
              : `BH-${targetBhNo} saved in RHD DESC (Webmap sync pending — click Retry Sync).`;

          setMsg({
            type: syncStatus === 'FAILED' ? 'warning' : 'success',
            text: `${statusLabel} UID: ${saved.borehole_uid || ''}`
          });

          if (win) {
            win.postMessage({
              type: 'DESC_BORELOG_SAVE_RESULT',
              ok: true,
              message: statusLabel,
              uid: saved.borehole_uid,
              syncStatus
            }, '*');
          }
          await loadBoreholes();
        } catch (err) {
          const errText = err?.message || 'Failed to save borelog.';
          setMsg({ type: 'error', text: errText });
          if (win) {
            win.postMessage({
              type: 'DESC_BORELOG_SAVE_RESULT',
              ok: false,
              error: errText
            }, '*');
          }
        }
      }
    };

    window.addEventListener('message', handleMessage);
    return () => window.removeEventListener('message', handleMessage);
  }, [acquisitionId, acquisitionType, chainageText, loadBoreholes]);

  const handleCountChange = (newCount) => {
    const val = Math.max(0, Math.min(40, parseInt(newCount, 10) || 0));
    setBhCount(val);
    if (onBoreholeCountChange) onBoreholeCountChange(val);
    if (activeBhIndex > val && val > 0) setActiveBhIndex(1);
  };

  const handleRetrySync = async () => {
    if (!acquisitionId) return;
    try {
      setRetrying(true);
      const updated = await api.retryBorelogWebmapSync(acquisitionType, acquisitionId, activeBhIndex);
      setMsg({
        type: updated.webmap_sync_status === 'FAILED' ? 'error' : 'success',
        text: updated.webmap_sync_status === 'FAILED'
          ? `Retry failed: ${updated.webmap_sync_error || 'Webmap unreachable'}`
          : `BH-${activeBhIndex} synced with Webmap (${updated.webmap_sync_status})!`
      });
      await loadBoreholes();
    } catch (err) {
      setMsg({ type: 'error', text: err.message });
    } finally {
      setRetrying(false);
    }
  };

  const handleDownloadJson = async () => {
    const existing = boreholeData[activeBhIndex];
    if (!acquisitionId || !existing) return;
    try {
      await api.downloadBorelogJson(
        acquisitionType,
        acquisitionId,
        activeBhIndex,
        existing.webmap_f_file || `${existing.borehole_uid || `BH-${activeBhIndex}`}.JSON`
      );
    } catch (err) {
      setMsg({ type: 'error', text: err.message });
    }
  };

  const activeBh = boreholeData[activeBhIndex] || null;
  const embedSrc = api.getWebmapBorelogEmbedUrl(readOnly);

  const renderSyncPill = (log) => {
    if (!log) {
      return <span className="px-2 py-0.5 text-[10px] font-bold rounded bg-slate-100 text-slate-600 border border-slate-200">Unsaved</span>;
    }
    const st = (log.webmap_sync_status || 'PENDING').toUpperCase();
    if (st === 'PUBLISHED') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-bold rounded bg-emerald-50 text-emerald-800 border border-emerald-200">
          <CheckCircle className="w-3 h-3" /> Published on Webmap
        </span>
      );
    }
    if (st === 'STAGED') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-bold rounded bg-sky-50 text-sky-800 border border-sky-200">
          <Clock className="w-3 h-3" /> Staged on Webmap (Auto-publishes on BDD transmission)
        </span>
      );
    }
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-bold rounded bg-amber-50 text-amber-800 border border-amber-200">
        <AlertTriangle className="w-3 h-3" /> Saved in DESC (Sync Pending)
      </span>
    );
  };

  return (
    <div className="space-y-4">
      {/* Top Controller Header */}
      <div className="eng-panel p-3.5 flex flex-wrap items-center justify-between gap-3 text-[#001139]">
        <div className="flex items-center space-x-3">
          <div className="bg-[#034081] px-2 py-1 text-white font-bold text-xs rounded-md" style={{ fontFamily: 'var(--font-caption)' }}>
            BH-GIS
          </div>
          <div>
            <div className="text-xs font-bold uppercase tracking-wider text-[#001139]" style={{ fontFamily: 'var(--font-display)' }}>
              Unified Webmap Borelog Entry &amp; Dual-Storage Module
            </div>
            <div className="text-[11px] text-[#5b6b7a]" style={{ fontFamily: 'var(--font-caption)' }}>
              Identical form &amp; canonical JSON stored in both RHD DESC (DB + NAS) and{' '}
              <a href="https://webmap.rhdbridge.com" target="_blank" rel="noreferrer" className="text-[#034081] font-bold hover:underline">
                webmap.rhdbridge.com
              </a>
            </div>
          </div>
        </div>

        {/* Counter (0 to 40) */}
        <div className="flex items-center space-x-2 text-xs" style={{ fontFamily: 'var(--font-ui)' }}>
          <span className="text-[#5b6b7a] font-semibold">Total Boreholes (0–40):</span>
          <input
            type="number"
            min="0"
            max="40"
            disabled={readOnly}
            value={bhCount}
            onChange={e => handleCountChange(e.target.value)}
            className={`w-16 p-1 text-center font-bold text-[#034081] outline-none tabular-nums border border-slate-300 rounded ${readOnly ? 'bg-slate-100 cursor-default' : 'bg-white'}`}
          />
        </div>
      </div>

      {msg && (
        <div
          className={`p-2.5 text-xs flex items-center justify-between border rounded ${
            msg.type === 'error'
              ? 'bg-red-50 text-red-800 border-red-300'
              : msg.type === 'warning'
              ? 'bg-amber-50 text-amber-900 border-amber-300'
              : 'bg-emerald-50 text-emerald-800 border-emerald-300'
          }`}
          style={{ fontFamily: 'var(--font-body)' }}
        >
          <span>{msg.text}</span>
          <button type="button" onClick={() => setMsg(null)} className="font-bold ml-4 cursor-pointer">✕</button>
        </div>
      )}

      {!acquisitionId && (
        <div className="p-3 bg-amber-50 border border-amber-300 text-amber-900 text-xs rounded">
          Save this {acquisitionType?.toLowerCase()} acquisition draft first so boreholes can be linked to its tracking code and synced with Webmap.
        </div>
      )}

      {bhCount === 0 ? (
        <div className="eng-panel p-8 text-center text-xs text-[#5b6b7a]" style={{ fontFamily: 'var(--font-body)' }}>
          No boreholes specified for this structure yet. Set <strong>Total Boreholes</strong> above (e.g., 2, 4, 8) to open the canonical Webmap Borelog Entry Form.
        </div>
      ) : (
        <div className="space-y-3">
          {/* Fluid Borehole Selectors (BH-01, BH-02...) */}
          <div className="fluid-tab-strip select-none">
            {Array.from({ length: bhCount }, (_, i) => i + 1).map(num => {
              const log = boreholeData[num];
              const st = (log?.webmap_sync_status || '').toUpperCase();
              const dotColor =
                st === 'PUBLISHED' ? 'bg-emerald-500' :
                st === 'STAGED' ? 'bg-sky-500' :
                log ? 'bg-amber-500' : 'bg-slate-300';
              return (
                <button
                  key={num}
                  type="button"
                  onClick={() => setActiveBhIndex(num)}
                  className={`fluid-tab-item ${activeBhIndex === num ? 'active' : ''}`}
                >
                  <span className="fluid-tab-badge">
                    {num < 10 ? `0${num}` : num}
                  </span>
                  <span>Borehole {num}</span>
                  <span className={`w-2 h-2 rounded-full ${dotColor}`} title={st || (log ? 'Saved in DESC' : 'Unsaved')} />
                </button>
              );
            })}
          </div>

          {/* Active Borehole Sync Bar */}
          <div className="eng-panel p-3 flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-bold text-[#001139]">BH-{activeBhIndex < 10 ? `0${activeBhIndex}` : activeBhIndex}</span>
              {renderSyncPill(activeBh)}
              {activeBh?.borehole_uid && (
                <span className="font-mono text-[10px] text-slate-600 bg-slate-100 px-2 py-0.5 rounded border border-slate-200">
                  UID: {activeBh.borehole_uid}
                </span>
              )}
              {readOnly && (
                <span className="px-2 py-0.5 text-[10px] font-bold rounded bg-slate-100 text-slate-700 border border-slate-200">
                  Read-Only Mode (Preview &amp; Export Enabled)
                </span>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {activeBh && (
                <button
                  type="button"
                  onClick={handleDownloadJson}
                  className="px-2.5 py-1 rounded bg-slate-100 hover:bg-slate-200 text-slate-800 font-semibold text-[11px] inline-flex items-center gap-1 border border-slate-300 cursor-pointer"
                >
                  <Download className="w-3.5 h-3.5" />
                  <span>Download DESC JSON</span>
                </button>
              )}
              {activeBh?.lat && activeBh?.lng && (
                <a
                  href={api.getWebmapPointUrl(null, `${activeBh.lat}, ${activeBh.lng}`)}
                  target="_blank"
                  rel="noreferrer"
                  className="px-2.5 py-1 rounded bg-sky-50 hover:bg-sky-100 text-sky-900 font-semibold text-[11px] inline-flex items-center gap-1 border border-sky-200"
                >
                  <ExternalLink className="w-3.5 h-3.5" />
                  <span>View on Webmap</span>
                </a>
              )}
              {!readOnly && activeBh && activeBh.webmap_sync_status !== 'PUBLISHED' && activeBh.webmap_sync_status !== 'STAGED' && (
                <button
                  type="button"
                  onClick={handleRetrySync}
                  disabled={retrying}
                  className="px-2.5 py-1 rounded bg-amber-600 hover:bg-amber-700 text-white font-semibold text-[11px] inline-flex items-center gap-1 cursor-pointer"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${retrying ? 'animate-spin' : ''}`} />
                  <span>{retrying ? 'Syncing...' : 'Retry Webmap Sync'}</span>
                </button>
              )}
            </div>
          </div>

          {activeBh?.webmap_sync_error && activeBh.webmap_sync_status === 'FAILED' && (
            <div className="p-2.5 bg-amber-50 border border-amber-300 text-amber-900 text-[11px] rounded font-mono">
              Last sync notice: {activeBh.webmap_sync_error}
            </div>
          )}

          {/* Embedded Canonical Webmap Borelog Entry Form */}
          <div className="rounded-lg overflow-hidden border border-slate-200 bg-white">
            <iframe
              ref={iframeRef}
              title={`RHD Webmap Borelog Entry — BH-${activeBhIndex}`}
              src={embedSrc}
              style={{ width: '100%', height: `${iframeHeight}px`, border: 'none', display: 'block' }}
            />
          </div>
        </div>
      )}
    </div>
  );
}
