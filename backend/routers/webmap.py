import os
import re
import json
import random
import string
import logging
import datetime
import urllib.request
import urllib.error
from typing import List, Optional, Dict, Any, Tuple
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.config import settings
from backend.database import get_db
from backend.models import BridgeAcquisition, CulvertAcquisition, BoreholeLog, User
from backend.schemas import BoreholeLogCreate, BoreholeLogResponse, CanonicalBorelogSubmitRequest
from backend.auth import get_current_user
from backend.security import validate_spt_value, validate_bangladesh_coordinates
from backend.services.nas_storage import nas_storage

logger = logging.getLogger("rhd_desc.webmap_borelogs")
router = APIRouter(prefix="/webmap", tags=["Webmap & Borelog GIS Integration"])

# Workflow statuses at or beyond BDD transmission qualify for auto-publishing on Webmap (Option 1C)
PUBLISHED_WORKFLOW_STATUSES = {
    "TRANSMITTED_TO_BDD_EE",
    "ASSIGNED_TO_BDD_EE",
    "ASSIGNED_TO_BDD_SDE",
    "DESIGN_PREPARED_PENDING_EE",
    "FORWARDED_TO_BDC_SE",
    "FORWARDED_TO_BMW_ACE",
    "DESIGN_APPROVED_COMPLETE",
    "DISPATCHED_TO_FIELD_SDE",
}

def is_acquisition_published_stage(item) -> bool:
    wf = (getattr(item, "workflow_status", None) or "").upper()
    exec_state = (getattr(item, "design_execution_state", None) or "").upper()
    return wf in PUBLISHED_WORKFLOW_STATUSES or exec_state in ("RUNNING", "SENT")

def get_webmap_candidate_urls() -> List[str]:
    candidates: List[str] = []
    for raw in (
        getattr(settings, "WEBMAP_INTERNAL_URL", ""),
        "http://webmap-backend-1:8484",
        "http://127.0.0.1:8484",
        getattr(settings, "WEBMAP_BASE_URL", "https://webmap.rhdbridge.com"),
    ):
        if raw:
            clean = raw.strip().rstrip("/")
            if clean and clean not in candidates:
                candidates.append(clean)
    return candidates

def call_webmap_sync_api(path: str, method: str = "POST", json_body: Optional[Dict[str, Any]] = None, timeout: int = 10) -> Tuple[int, bytes, str]:
    last_err = None
    data_bytes = json.dumps(json_body).encode("utf-8") if json_body is not None else None
    headers = {
        "User-Agent": "RHD-DESC-Borelog-Sync",
        "X-DESC-Sync-Secret": settings.DESC_WEBMAP_SHARED_SECRET,
    }
    if data_bytes is not None:
        headers["Content-Type"] = "application/json"

    for base in get_webmap_candidate_urls():
        url = f"{base}{path}"
        try:
            req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read(), base
        except urllib.error.HTTPError as he:
            return he.code, he.read(), base
        except Exception as e:
            last_err = e
            continue
    raise RuntimeError(f"Could not reach RHD Webmap sync API ({path}): {last_err}")

def _ensure_canonical_uid(original_name: str, existing_uid: Optional[str] = None) -> Tuple[str, str, str, str]:
    if existing_uid and len(existing_uid.strip()) >= 20:
        clean_uid = re.sub(r'[^A-Za-z0-9_\-]', '_', existing_uid.strip())
        parts = clean_uid.split("-")
        b_name = "-".join(parts[:-2])[:38] if len(parts) >= 3 else clean_uid[:38]
        borelog_id = (parts[-2] + parts[-1]) if len(parts) >= 3 else clean_uid[-16:]
        return b_name, borelog_id, clean_uid, f"{clean_uid}.JSON"

    b_name = re.sub(r'[\\/*?:"<>|]', '_', (original_name or "DESC-BH").strip())
    if len(b_name) > 38:
        b_name = b_name[:38]
    elif len(b_name) < 38:
        needed = 38 - len(b_name)
        if needed == 1:
            b_name = b_name + "-"
        else:
            b_name = b_name + "-" + "".join(random.choices(string.ascii_letters + string.digits, k=needed - 1))

    date_str = datetime.datetime.now().strftime("%d%m%Y")
    rand_str = "".join(random.choices(string.ascii_letters + string.digits, k=8))
    borelog_id = date_str + rand_str
    uid = f"{b_name}-{date_str}-{rand_str}"
    return b_name, borelog_id, uid, f"{uid}.JSON"

def _can_user_edit_borelogs(user: User, item) -> bool:
    role = (user.role or "").upper()
    if role in (
        settings.ROLE_SUPREME,
        settings.ROLE_WEBMASTER,
        settings.ROLE_BDD_EE,
        settings.ROLE_BDD_SDE,
        settings.ROLE_BDC_SE,
        settings.ROLE_BMW_ACE,
    ):
        return True
    if role in (settings.ROLE_FIELD_SAE, settings.ROLE_FIELD_SDE, settings.ROLE_FIELD_EE):
        if item.division_id and user.office_division_id:
            return int(user.office_division_id) == int(item.division_id)
        return True
    return False

def _load_acquisition(db: Session, acq_type: str, acq_id: int):
    t = (acq_type or "").upper()
    if t == "BRIDGE":
        return t, db.query(BridgeAcquisition).filter(BridgeAcquisition.id == acq_id).first()
    if t == "CULVERT":
        return t, db.query(CulvertAcquisition).filter(CulvertAcquisition.id == acq_id).first()
    raise HTTPException(status_code=400, detail="Invalid acquisition_type (must be BRIDGE or CULVERT)")

def promote_acquisition_borelogs_on_webmap(item, acq_type: str, db: Session) -> Dict[str, Any]:
    """
    Option 1C workflow hook: when a Bridge or Culvert demand enters BDD/approved workflow stages,
    automatically promote all linked borelogs on Webmap from Awaiting Borelogs -> Appended Borelogs.
    """
    if not is_acquisition_published_stage(item):
        return {"promoted": 0, "failed": 0, "skipped": True}

    acq_upper = (acq_type or "").upper()
    logs = db.query(BoreholeLog).filter(
        BoreholeLog.acquisition_type == acq_upper,
        BoreholeLog.acquisition_id == item.id
    ).all()

    promoted = 0
    failed = 0
    for bh in logs:
        if bh.webmap_sync_status == "PUBLISHED":
            continue
        try:
            if bh.webmap_sync_status == "STAGED" and bh.borehole_uid:
                status_code, body, _ = call_webmap_sync_api(f"/api/borelog/promote-from-desc/{bh.borehole_uid}", method="POST")
                if status_code == 200:
                    bh.webmap_sync_status = "PUBLISHED"
                    bh.webmap_synced_at = datetime.datetime.utcnow()
                    bh.webmap_sync_error = None
                    promoted += 1
                    continue
                if status_code != 404:
                    bh.webmap_sync_error = f"Promote HTTP {status_code}: {body.decode('utf-8', 'ignore')[:200]}"
                    failed += 1
                    continue

            # If not yet staged on Webmap (e.g. FAILED/PENDING or 404 on promote), push canonical payload as published
            if bh.canonical_geojson:
                canonical_payload = json.loads(bh.canonical_geojson)
                status_code, body, _ = call_webmap_sync_api(
                    "/api/borelog/ingest-from-desc",
                    method="POST",
                    json_body={
                        "payload": canonical_payload,
                        "uid": bh.borehole_uid,
                        "f_file": bh.webmap_f_file,
                        "structure_code": item.code,
                        "acquisition_type": acq_upper,
                        "acquisition_id": item.id,
                        "borehole_no": bh.borehole_no,
                        "publish_mode": "published",
                    },
                )
                if status_code == 200:
                    res = json.loads(body.decode("utf-8"))
                    bh.borehole_uid = res.get("uid") or bh.borehole_uid
                    bh.webmap_f_file = res.get("f_file") or bh.webmap_f_file
                    bh.webmap_sync_status = "PUBLISHED"
                    bh.webmap_synced_at = datetime.datetime.utcnow()
                    bh.webmap_sync_error = None
                    promoted += 1
                else:
                    bh.webmap_sync_error = f"Publish HTTP {status_code}: {body.decode('utf-8', 'ignore')[:200]}"
                    failed += 1
        except Exception as e:
            logger.warning("Webmap borelog promotion notice for %s BH-%s: %s", item.code, bh.borehole_no, e)
            bh.webmap_sync_error = str(e)[:300]
            failed += 1

    if logs:
        db.commit()
    return {"promoted": promoted, "failed": failed, "skipped": False}

class CoordinateExtractRequest(BaseModel):
    input_text: str

class CoordinateExtractResponse(BaseModel):
    lat: Optional[float] = None
    lng: Optional[float] = None
    chainage: Optional[str] = None
    chainage_km: Optional[float] = None
    chainage_m: Optional[float] = None
    formatted_coords: Optional[str] = None
    webmap_link: Optional[str] = None

@router.post("/extract-coordinates", response_model=CoordinateExtractResponse)
def extract_coordinates(req: CoordinateExtractRequest):
    text = req.input_text.strip()
    lat = None
    lng = None
    chainage = None
    chainage_km = None
    chainage_m = None

    # 1. Regex for webmap.rhdbridge.com or google maps query params (?lat=23.123&lng=90.456)
    m_url = re.search(r'[?&]lat=([0-9.-]+)&lng=([0-9.-]+)', text)
    if m_url:
        lat = float(m_url.group(1))
        lng = float(m_url.group(2))

    # 2. Regex for google maps /@23.123,90.456
    if not lat:
        m_at = re.search(r'@([0-9.-]+),([0-9.-]+)', text)
        if m_at:
            lat = float(m_at.group(1))
            lng = float(m_at.group(2))

    # 3. Regex for comma separated lat,lng: "23.4567, 90.8765" or "23.4567,90.8765"
    if not lat:
        m_raw = re.search(r'([0-9]{1,2}\.[0-9]+)\s*,\s*([0-9]{1,3}\.[0-9]+)', text)
        if m_raw:
            lat = float(m_raw.group(1))
            lng = float(m_raw.group(2))

    # 4. Chainage extraction: e.g., "Ch 194+210" or "Ch 12+450" or "194+210"
    m_ch = re.search(r'(?:Ch|Chainage)?\s*([0-9]+)\+([0-9]+(?:\.[0-9]+)?)', text, re.IGNORECASE)
    if m_ch:
        chainage = f"Ch {m_ch.group(1)}+{m_ch.group(2)}"
        try:
            chainage_km = float(m_ch.group(1))
            chainage_m = float(m_ch.group(2))
        except Exception:
            pass

    formatted = f"{lat:.6f}, {lng:.6f}" if lat and lng else None
    webmap_link = f"{settings.WEBMAP_BASE_URL}/?lat={lat:.6f}&lng={lng:.6f}" if lat and lng else None

    return CoordinateExtractResponse(
        lat=lat,
        lng=lng,
        chainage=chainage,
        chainage_km=chainage_km,
        chainage_m=chainage_m,
        formatted_coords=formatted,
        webmap_link=webmap_link
    )

@router.get("/features.geojson")
@router.get("/geojson")
def get_webmap_features_geojson(db: Session = Depends(get_db)):
    bridges = db.query(BridgeAcquisition).all()
    culverts = db.query(CulvertAcquisition).all()

    features = []

    for b in bridges:
        if b.location_lat_lng:
            try:
                parts = [float(p.strip()) for p in b.location_lat_lng.split(",")]
                if len(parts) == 2:
                    lat, lng = parts[0], parts[1]
                    features.append({
                        "type": "Feature",
                        "geometry": {
                            "type": "Point",
                            "coordinates": [lng, lat]
                        },
                        "properties": {
                            "id": b.id,
                            "type": "BRIDGE",
                            "code": b.code,
                            "name": b.bridge_name or "Unnamed Bridge",
                            "road_name": b.road_name or "N/A",
                            "chainage": b.location_chainage_gps_text or "N/A",
                            "channel": b.river_channel_name or "N/A",
                            "channel_width_m": b.channel_width_m,
                            "workflow_status": b.workflow_status,
                            "total_boreholes": b.total_borehole_count,
                            "webmap_url": f"{settings.WEBMAP_BASE_URL}/?code={b.code}&lat={lat}&lng={lng}"
                        }
                    })
            except Exception:
                pass

    for c in culverts:
        if c.location_lat_lng:
            try:
                parts = [float(p.strip()) for p in c.location_lat_lng.split(",")]
                if len(parts) == 2:
                    lat, lng = parts[0], parts[1]
                    features.append({
                        "type": "Feature",
                        "geometry": {
                            "type": "Point",
                            "coordinates": [lng, lat]
                        },
                        "properties": {
                            "id": c.id,
                            "type": "CULVERT",
                            "code": c.code,
                            "name": c.culvert_name or "Unnamed Culvert",
                            "road_name": c.road_name or "N/A",
                            "chainage": c.location_chainage_lrp_gps or "N/A",
                            "culvert_type": c.existing_culvert_type or "N/A",
                            "workflow_status": c.workflow_status,
                            "total_boreholes": c.total_borehole_count,
                            "webmap_url": f"{settings.WEBMAP_BASE_URL}/?code={c.code}&lat={lat}&lng={lng}"
                        }
                    })
            except Exception:
                pass

    return {
        "type": "FeatureCollection",
        "features": features
    }

# --- Borehole CRUD ---
@router.get("/borelogs/{acq_type}/{acq_id}", response_model=List[BoreholeLogResponse])
def get_borehole_logs(
    acq_type: str,
    acq_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    return db.query(BoreholeLog).filter(
        BoreholeLog.acquisition_type == acq_type.upper(),
        BoreholeLog.acquisition_id == acq_id
    ).order_by(BoreholeLog.borehole_no).all()

@router.post("/borelogs/{acq_type}/{acq_id}", response_model=BoreholeLogResponse)
def save_borehole_log(
    acq_type: str,
    acq_id: int,
    data: BoreholeLogCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    acq_type_upper = acq_type.upper()

    # Input Validation: Coordinates, Water table, and SPT bounds
    if data.lat is not None and data.lng is not None:
        validate_bangladesh_coordinates(data.lat, data.lng)

    if data.water_table_depth is not None and data.water_table_depth < 0:
        raise HTTPException(status_code=400, detail="Water table depth cannot be negative.")

    if data.spt_json:
        try:
            spt_list = json.loads(data.spt_json)
            if isinstance(spt_list, list):
                for item in spt_list:
                    if isinstance(item, dict):
                        depth = item.get("depth")
                        n_val = item.get("n_value")
                        if depth is not None and (float(depth) < 0 or float(depth) > 200.0):
                            raise HTTPException(status_code=400, detail="Borehole SPT depth must be between 0.0 and 200.0 meters.")
                        if n_val is not None:
                            validate_spt_value(int(n_val))
        except (json.JSONDecodeError, ValueError):
            raise HTTPException(status_code=400, detail="Invalid spt_json structure or value.")
    
    # Check if this borehole_no already exists for this acquisition
    existing = db.query(BoreholeLog).filter(
        BoreholeLog.acquisition_type == acq_type_upper,
        BoreholeLog.acquisition_id == acq_id,
        BoreholeLog.borehole_no == data.borehole_no
    ).first()

    if existing:
        for k, v in data.model_dump().items():
            setattr(existing, k, v)
        db.commit()
        db.refresh(existing)
        target = existing
    else:
        new_bh = BoreholeLog(**data.model_dump())
        db.add(new_bh)
        db.commit()
        db.refresh(new_bh)
        target = new_bh

    # Update total borehole count in parent acquisition
    total_count = db.query(BoreholeLog).filter(
        BoreholeLog.acquisition_type == acq_type_upper,
        BoreholeLog.acquisition_id == acq_id
    ).count()

    if acq_type_upper == "BRIDGE":
        b_parent = db.query(BridgeAcquisition).filter(BridgeAcquisition.id == acq_id).first()
        if b_parent and b_parent.total_borehole_count < total_count:
            b_parent.total_borehole_count = total_count
            db.commit()
    elif acq_type_upper == "CULVERT":
        c_parent = db.query(CulvertAcquisition).filter(CulvertAcquisition.id == acq_id).first()
        if c_parent and c_parent.total_borehole_count < total_count:
            c_parent.total_borehole_count = total_count
            db.commit()

    return target

@router.post("/sync-borelogs")
def sync_webmap_borelog(payload: Dict[str, Any], db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """
    Accepts the exact JSON payload format generated by the borelog entry system on https://webmap.rhdbridge.com
    and associates it with the corresponding Bridge or Culvert dossier.
    """
    code = payload.get("structure_code")
    if not code:
        raise HTTPException(status_code=400, detail="Missing structure_code in sync payload")

    target_acq = None
    acq_type = "BRIDGE"
    if "BRG" in code:
        target_acq = db.query(BridgeAcquisition).filter(BridgeAcquisition.code == code).first()
        acq_type = "BRIDGE"
    elif "CLV" in code:
        target_acq = db.query(CulvertAcquisition).filter(CulvertAcquisition.code == code).first()
        acq_type = "CULVERT"

    if not target_acq:
        raise HTTPException(status_code=404, detail=f"No acquisition record found for code: {code}")

    bh_no = payload.get("borehole_no", 1)
    bh_uid = payload.get("borehole_uid") or payload.get("UID")
    
    bh = db.query(BoreholeLog).filter(
        BoreholeLog.acquisition_type == acq_type,
        BoreholeLog.acquisition_id == target_acq.id,
        BoreholeLog.borehole_no == bh_no
    ).first()

    strata = json.dumps(payload.get("strata", []))
    spt = json.dumps(payload.get("spt", []))
    sample = json.dumps(payload.get("samples", []))
    lab = json.dumps(payload.get("lab", {}))

    if not bh:
        bh = BoreholeLog(
            acquisition_type=acq_type,
            acquisition_id=target_acq.id,
            borehole_no=bh_no,
            borehole_uid=bh_uid,
            chainage=payload.get("chainage"),
            lat=payload.get("lat"),
            lng=payload.get("lng"),
            ground_bed_rl=payload.get("ground_rl"),
            water_table_depth=payload.get("water_table"),
            remarks=payload.get("remarks"),
            strata_json=strata,
            spt_json=spt,
            sample_json=sample,
            lab_json=lab
        )
        db.add(bh)
    else:
        bh.borehole_uid = bh_uid
        bh.chainage = payload.get("chainage")
        bh.lat = payload.get("lat")
        bh.lng = payload.get("lng")
        bh.ground_bed_rl = payload.get("ground_rl")
        bh.water_table_depth = payload.get("water_table")
        bh.remarks = payload.get("remarks")
        bh.strata_json = strata
        bh.spt_json = spt
        bh.sample_json = sample
        bh.lab_json = lab

    db.commit()
    db.refresh(bh)
    return {"success": True, "message": "Borehole synchronized with Webmap ecosystem.", "borehole_id": bh.id}


@router.post("/borelogs/{acq_type}/{acq_id}/submit-canonical", response_model=BoreholeLogResponse)
def submit_canonical_borelog(
    acq_type: str,
    acq_id: int,
    req: CanonicalBorelogSubmitRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Canonical Webmap-format Borelog submission from RHD DESC TAB-06:
      1. Authorizes Field division holder + BDD / BDC / BMW / Webmaster / Supreme officers.
      2. Stores the full canonical Webmap GeoJSON in DESC's BoreholeLog table AND NAS hierarchy.
      3. Pushes the canonical borelog to RHD Webmap (staged while demand is in field review,
         or published directly if demand is already transmitted to BDD — Option 1C) with upsert-in-place.
    """
    acq_upper, parent = _load_acquisition(db, acq_type, acq_id)
    if not parent:
        raise HTTPException(status_code=404, detail=f"{acq_upper} acquisition #{acq_id} not found")

    if not _can_user_edit_borelogs(current_user, parent):
        raise HTTPException(
            status_code=403,
            detail="Only the originating Field Division officers or Bridge Design Division / Webmaster personnel can edit borelogs."
        )

    payload = req.payload or {}
    props = payload.setdefault("properties", {})
    geom = payload.setdefault("geometry", {"type": "Point", "coordinates": [0, 0]})
    coords = geom.get("coordinates") or [0, 0]

    try:
        lat = float(coords[0])
        lng = float(coords[1])
        if lat > lng:
            lat, lng = lng, lat
        validate_bangladesh_coordinates(lat, lng)
        geom["coordinates"] = [lat, lng]
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=422, detail="Valid borehole GPS coordinates (Latitude, Longitude) are required.")

    existing = db.query(BoreholeLog).filter(
        BoreholeLog.acquisition_type == acq_upper,
        BoreholeLog.acquisition_id == acq_id,
        BoreholeLog.borehole_no == req.borehole_no
    ).first()

    default_name = str(props.get("borelog_name") or props.get("name") or f"{parent.code}-BH-{req.borehole_no}")
    b_name, borelog_id, uid, f_file = _ensure_canonical_uid(
        default_name,
        existing_uid=(existing.borehole_uid if existing else None) or props.get("uid")
    )

    props["borelog_name"] = b_name
    props["borelog_id"] = borelog_id
    props["uid"] = uid
    props["desc_structure_code"] = parent.code
    props["desc_acquisition_type"] = acq_upper
    props["desc_acquisition_id"] = acq_id
    props["borehole_no"] = req.borehole_no

    canonical_str = json.dumps(payload, indent=2, ensure_ascii=False)
    strata_list = props.get("strata") or []
    spt_list = props.get("spt_data") or []
    lab_bundle = {
        "atterberg_test_data": props.get("atterberg_test_data") or [],
        "grain_size_analysis_data": props.get("grain_size_analysis_data") or [],
        "cpt_data": props.get("cpt_data") or [],
        "direct_shear_test_data": props.get("direct_shear_test_data") or [],
        "consolidation_test_data": props.get("consolidation_test_data") or [],
        "triaxial_test_data": props.get("triaxial_test_data") or [],
    }

    rl_val = props.get("rl_m")
    wt_val = props.get("water_table_m")

    # 1. Persist canonical JSON to DESC NAS hierarchy
    nas_rel_path = None
    try:
        _, nas_rel_path = nas_storage.save_borelog_json(parent, f_file, payload)
    except Exception as nas_err:
        logger.warning("NAS borelog JSON write notice for %s: %s", f_file, nas_err)

    # 2. Upsert BoreholeLog row in DESC database
    if existing:
        bh = existing
    else:
        bh = BoreholeLog(
            acquisition_type=acq_upper,
            acquisition_id=acq_id,
            borehole_no=req.borehole_no,
        )
        db.add(bh)

    bh.borehole_uid = uid
    bh.webmap_f_file = f_file
    bh.chainage = req.chainage or bh.chainage or getattr(parent, "location_chainage_gps_text", None) or getattr(parent, "location_chainage_lrp_gps", None)
    bh.lat = lat
    bh.lng = lng
    bh.ground_bed_rl = float(rl_val) if rl_val not in (None, "") else None
    bh.water_table_depth = float(wt_val) if wt_val not in (None, "") else None
    bh.remarks = props.get("comments") or ""
    bh.strata_json = json.dumps(strata_list)
    bh.spt_json = json.dumps(spt_list)
    bh.lab_json = json.dumps(lab_bundle)
    bh.canonical_geojson = canonical_str
    bh.nas_json_path = nas_rel_path
    bh.webmap_sync_status = "PENDING"
    bh.webmap_sync_error = None
    db.commit()
    db.refresh(bh)

    # Update parent borehole count
    total_count = db.query(BoreholeLog).filter(
        BoreholeLog.acquisition_type == acq_upper,
        BoreholeLog.acquisition_id == acq_id
    ).count()
    if (parent.total_borehole_count or 0) < total_count:
        parent.total_borehole_count = total_count
        db.commit()

    # 3. Push canonical borelog to RHD Webmap (Option 1C: staged while in field, published once in BDD)
    publish_mode = "published" if is_acquisition_published_stage(parent) else "staged"
    try:
        status_code, body, _ = call_webmap_sync_api(
            "/api/borelog/ingest-from-desc",
            method="POST",
            json_body={
                "payload": payload,
                "uid": uid,
                "f_file": f_file,
                "structure_code": parent.code,
                "acquisition_type": acq_upper,
                "acquisition_id": acq_id,
                "borehole_no": req.borehole_no,
                "publish_mode": publish_mode,
            },
        )
        if status_code == 200:
            res = json.loads(body.decode("utf-8"))
            bh.borehole_uid = res.get("uid") or uid
            bh.webmap_f_file = res.get("f_file") or f_file
            bh.webmap_sync_status = "PUBLISHED" if res.get("publish_mode") == "published" else "STAGED"
            bh.webmap_synced_at = datetime.datetime.utcnow()
            bh.webmap_sync_error = None
            # Re-sync NAS JSON if Webmap finalized UID/borelog_id
            if bh.borehole_uid != uid:
                props["uid"] = bh.borehole_uid
                props["borelog_id"] = res.get("borelog_id") or borelog_id
                bh.canonical_geojson = json.dumps(payload, indent=2, ensure_ascii=False)
                try:
                    _, bh.nas_json_path = nas_storage.save_borelog_json(parent, bh.webmap_f_file, payload)
                except Exception:
                    pass
        elif status_code == 422:
            # Propagate geotechnical validation error directly to user
            err_body = body.decode("utf-8", "ignore")
            try:
                detail = json.loads(err_body).get("detail", err_body)
            except Exception:
                detail = err_body
            bh.webmap_sync_status = "FAILED"
            bh.webmap_sync_error = str(detail)[:400]
            db.commit()
            raise HTTPException(status_code=422, detail=detail)
        else:
            bh.webmap_sync_status = "FAILED"
            bh.webmap_sync_error = f"Webmap returned HTTP {status_code}: {body.decode('utf-8', 'ignore')[:250]}"
    except HTTPException:
        raise
    except Exception as sync_err:
        logger.warning("Webmap borelog sync deferred for %s BH-%s: %s", parent.code, req.borehole_no, sync_err)
        bh.webmap_sync_status = "FAILED"
        bh.webmap_sync_error = str(sync_err)[:300]

    db.commit()
    db.refresh(bh)

    # Refresh parent demand NAS manifest to include updated borelogs index
    try:
        nas_storage.sync_demand_json(parent, db)
    except Exception as e:
        logger.debug("NAS demand manifest refresh notice after borelog save: %s", e)

    return bh


@router.get("/borelogs/{acq_type}/{acq_id}/{borehole_no}/json")
def download_canonical_borelog_json(
    acq_type: str,
    acq_id: int,
    borehole_no: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Returns the complete canonical Webmap Borelog JSON stored in RHD DESC."""
    acq_upper, _ = _load_acquisition(db, acq_type, acq_id)
    bh = db.query(BoreholeLog).filter(
        BoreholeLog.acquisition_type == acq_upper,
        BoreholeLog.acquisition_id == acq_id,
        BoreholeLog.borehole_no == borehole_no
    ).first()
    if not bh:
        raise HTTPException(status_code=404, detail="Borehole record not found")

    if bh.canonical_geojson:
        payload = json.loads(bh.canonical_geojson)
    else:
        payload = {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [bh.lat or 0, bh.lng or 0]},
            "properties": {
                "borelog_name": bh.borehole_uid or f"BH-{bh.borehole_no}",
                "uid": bh.borehole_uid,
                "rl_m": bh.ground_bed_rl,
                "water_table_m": bh.water_table_depth,
                "comments": bh.remarks or "",
                "strata": json.loads(bh.strata_json) if bh.strata_json else [],
                "spt_data": json.loads(bh.spt_json) if bh.spt_json else [],
            }
        }
    fname = bh.webmap_f_file or f"{bh.borehole_uid or f'BH-{borehole_no}'}.JSON"
    return JSONResponse(
        content=payload,
        headers={"Content-Disposition": f'attachment; filename="{fname}"'}
    )


@router.post("/borelogs/{acq_type}/{acq_id}/{borehole_no}/retry-sync", response_model=BoreholeLogResponse)
def retry_borelog_webmap_sync(
    acq_type: str,
    acq_id: int,
    borehole_no: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """Retries pushing a previously saved DESC borelog JSON to RHD Webmap."""
    acq_upper, parent = _load_acquisition(db, acq_type, acq_id)
    if not parent:
        raise HTTPException(status_code=404, detail=f"{acq_upper} acquisition #{acq_id} not found")
    if not _can_user_edit_borelogs(current_user, parent):
        raise HTTPException(status_code=403, detail="Unauthorized to sync borelogs for this dossier")

    bh = db.query(BoreholeLog).filter(
        BoreholeLog.acquisition_type == acq_upper,
        BoreholeLog.acquisition_id == acq_id,
        BoreholeLog.borehole_no == borehole_no
    ).first()
    if not bh or not bh.canonical_geojson:
        raise HTTPException(status_code=404, detail="Canonical borelog JSON not found for this borehole")

    payload = json.loads(bh.canonical_geojson)
    publish_mode = "published" if is_acquisition_published_stage(parent) else "staged"
    try:
        status_code, body, _ = call_webmap_sync_api(
            "/api/borelog/ingest-from-desc",
            method="POST",
            json_body={
                "payload": payload,
                "uid": bh.borehole_uid,
                "f_file": bh.webmap_f_file,
                "structure_code": parent.code,
                "acquisition_type": acq_upper,
                "acquisition_id": acq_id,
                "borehole_no": bh.borehole_no,
                "publish_mode": publish_mode,
            },
        )
        if status_code == 200:
            res = json.loads(body.decode("utf-8"))
            bh.borehole_uid = res.get("uid") or bh.borehole_uid
            bh.webmap_f_file = res.get("f_file") or bh.webmap_f_file
            bh.webmap_sync_status = "PUBLISHED" if res.get("publish_mode") == "published" else "STAGED"
            bh.webmap_synced_at = datetime.datetime.utcnow()
            bh.webmap_sync_error = None
        else:
            bh.webmap_sync_status = "FAILED"
            bh.webmap_sync_error = f"Webmap HTTP {status_code}: {body.decode('utf-8', 'ignore')[:250]}"
    except Exception as e:
        bh.webmap_sync_status = "FAILED"
        bh.webmap_sync_error = str(e)[:300]

    db.commit()
    db.refresh(bh)
    return bh
