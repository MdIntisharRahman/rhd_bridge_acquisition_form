import os
import re
import json
import logging
from typing import Optional, List, Dict, Any, Tuple
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import desc

from backend.config import settings
from backend.database import get_db
from backend.models import (
    BridgeAcquisition, CulvertAcquisition, Attachment, WorkflowAuditLog,
    RhdDivision, RhdZone, User
)
from backend.auth import verify_password
from backend.services.nas_storage import nas_storage
from backend.jurisdiction import get_vested_design_division

logger = logging.getLogger("rhd_desc.webmap_exchange")

router = APIRouter(prefix="/exchange/webmap", tags=["Webmap Interoperability"])

# Palette sourced from sources/navy-benim-steelblue-arctic-ice.jpg
COLOR_DEMAND = "#112047"      # Deep Navy
COLOR_PROCESSING = "#1c508c"  # Denim Blue
COLOR_DELIVERED = "#3699c2"   # Steel Blue
COLOR_ARCTIC_ICE = "#95d4e5"  # Arctic Ice Accent
COLOR_ARCTIC_WASH = "#e7f0f5" # Pale Arctic Wash

# Stage criteria based on workflow and execution state
STAGE_DEMAND = "demand"
STAGE_PROCESSING = "processing"
STAGE_DELIVERED = "delivered"

# Authentic geographic centroids [lng, lat] for all 64 RHD Field Divisions in Bangladesh
DIVISION_CENTROIDS: Dict[str, Tuple[float, float]] = {
    "barishal": (90.3699, 22.7010),
    "barisal": (90.3699, 22.7010),
    "bhola": (90.6525, 22.6859),
    "jhalokati": (90.1987, 22.6406),
    "pirojpur": (89.9720, 22.5841),
    "barguna": (90.1121, 22.1592),
    "patuakhali": (90.3298, 22.3596),
    "chattogram": (91.8317, 22.3384),
    "chittagong": (91.8317, 22.3384),
    "cox's bazar": (91.9882, 21.4272),
    "coxsbazar": (91.9882, 21.4272),
    "bandarban": (92.2185, 22.1953),
    "khagrachhari": (91.9847, 23.1193),
    "rangamati": (92.1752, 22.6533),
    "brahmanbaria": (91.1115, 23.9571),
    "chandpur": (90.6502, 23.2333),
    "comilla": (91.1809, 23.4607),
    "cumilla": (91.1809, 23.4607),
    "feni": (91.3976, 23.0159),
    "lakshmipur": (90.8282, 22.9447),
    "noakhali": (91.0973, 22.8696),
    "dhaka": (90.4125, 23.8103),
    "gazipur": (90.4289, 23.9999),
    "manikganj": (90.0047, 23.8644),
    "munshiganj": (90.5305, 23.5422),
    "narayanganj": (90.5000, 23.6238),
    "narsingdi": (90.7177, 23.9322),
    "faridpur": (89.8429, 23.6071),
    "rajbari": (89.6445, 23.7574),
    "gopalganj": (89.8266, 23.0051),
    "madaripur": (90.1978, 23.1641),
    "shariatpur": (90.3478, 23.2423),
    "jashore": (89.2081, 23.1634),
    "jessore": (89.2081, 23.1634),
    "magura": (89.4198, 23.4873),
    "narail": (89.5127, 23.1725),
    "bagerhat": (89.7895, 22.6516),
    "khulna": (89.5403, 22.8456),
    "satkhira": (89.0705, 22.7185),
    "chuadanga": (88.8418, 23.6402),
    "jhenaidah": (89.1726, 23.5450),
    "kushtia": (89.1204, 23.9013),
    "meherpur": (88.6318, 23.7622),
    "jamalpur": (89.9477, 24.9375),
    "sherpur": (90.0153, 25.0205),
    "tangail": (89.9167, 24.2513),
    "kishoreganj": (90.7766, 24.4449),
    "mymensingh": (90.4203, 24.7471),
    "netrokona": (90.7279, 24.8709),
    "natore": (88.9859, 24.4206),
    "pabna": (89.2332, 24.0063),
    "sirajganj": (89.7007, 24.4534),
    "naogaon": (88.9318, 24.7936),
    "nawabganj": (88.2775, 24.5965),
    "chapainawabganj": (88.2775, 24.5965),
    "rajshahi": (88.6042, 24.3745),
    "bogura": (89.3711, 24.8481),
    "bogra": (89.3711, 24.8481),
    "gaibandha": (89.5281, 25.3287),
    "joypurhat": (89.0227, 25.0968),
    "dinajpur": (88.6354, 25.6217),
    "nilphamari": (88.8561, 25.9318),
    "panchagarh": (88.5542, 26.3411),
    "thakurgaon": (88.4617, 26.0337),
    "kurigram": (89.6487, 25.8054),
    "lalmonirhat": (89.4400, 25.9172),
    "rangpur": (89.2517, 25.7439),
    "habiganj": (91.4155, 24.3749),
    "moulvibazar": (91.7774, 24.4829),
    "sunamganj": (91.3950, 25.0658),
    "sylhet": (91.8687, 24.8949),
}


class WebmapAuthVerifyRequest(BaseModel):
    username: str
    password: str


def is_reference_example_code(code: Optional[str]) -> bool:
    """Identifies the 64 auto-seeded EX-BRG-* and EX-CLV-* division reference templates."""
    if not code:
        return False
    u = code.strip().upper()
    return u.startswith("EX-BRG-") or u.startswith("EX-CLV-")


def resolve_bdd_number_from_division(div: Optional[RhdDivision]) -> Optional[int]:
    """Resolves a Bridge Design Division ORM row (ID 72/73/74 or code BDD_1/2/3) to 1, 2, or 3."""
    if not div:
        return None
    code = (div.code or "").upper()
    name = (div.name or "").lower()
    if code == "BDD_1" or "division-1" in name or "division 1" in name:
        return 1
    if code == "BDD_2" or "division-2" in name or "division 2" in name:
        return 2
    if code == "BDD_3" or "division-3" in name or "division 3" in name:
        return 3
    return None


def resolve_demand_stage(item: BridgeAcquisition | CulvertAcquisition) -> str:
    """
    Determines whether a demand is in Demand, Processing, or Delivered stage:
    - Demand: Newly initialized draft or field demand awaiting acceptance into Bridge Design Division.
    - Processing: Accepted into Bridge Design Division, undergoing modeling/vetting.
    - Delivered: Approved and dispatched back to the field.
    """
    wf = (item.workflow_status or "").upper()
    exec_state = (getattr(item, "design_execution_state", None) or "").upper()

    if wf in ("DESIGN_APPROVED_COMPLETE", "DISPATCHED_TO_FIELD_SDE") or exec_state == "SENT":
        return STAGE_DELIVERED

    if wf in (
        "TRANSMITTED_TO_BDD_EE",
        "ASSIGNED_TO_BDD_SDE",
        "DESIGN_PREPARED_PENDING_EE",
        "FORWARDED_TO_BDC_SE",
        "FORWARDED_TO_FIELD_SE",
        "FORWARDED_TO_FIELD_ACE",
        "FORWARDED_TO_BMW_ACE",
        "ASSIGNED_TO_BDD_EE"
    ) or exec_state == "RUNNING":
        return STAGE_PROCESSING

    return STAGE_DEMAND


def get_item_bdd_division(item: BridgeAcquisition | CulvertAcquisition, db: Session) -> int:
    """
    Returns the Bridge Design Division number (1, 2, or 3) vested with this demand.
    Handles both direct 1/2/3 integer values and foreign-key RhdDivision IDs (e.g. 72, 73, 74).
    """
    assigned_id = getattr(item, "assigned_bdd_division_id", None)
    if assigned_id in (1, 2, 3):
        return int(assigned_id)

    if assigned_id:
        assigned_div = db.query(RhdDivision).filter(RhdDivision.id == assigned_id).first()
        resolved = resolve_bdd_number_from_division(assigned_div)
        if resolved in (1, 2, 3):
            return resolved

    vested = get_vested_design_division(
        db,
        zone_id=item.zone_id,
        circle_id=item.circle_id,
        division_id=item.division_id
    )
    if isinstance(vested, int) and vested in (1, 2, 3):
        return vested
    resolved_vested = resolve_bdd_number_from_division(vested)
    if resolved_vested in (1, 2, 3):
        return resolved_vested

    return 1


def _extract_lat_lng_from_text(raw: Optional[str]) -> Optional[Tuple[float, float]]:
    """Extracts valid Bangladesh (lng, lat) from 'lat, lng' or URLs containing coordinates."""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None

    # 1. URL query params ?lat=23.45&lng=90.87
    m_url = re.search(r'[?&]lat=([0-9.-]+)&lng=([0-9.-]+)', text, re.IGNORECASE)
    if m_url:
        try:
            lat, lng = float(m_url.group(1)), float(m_url.group(2))
            if 20.0 <= lat <= 27.0 and 88.0 <= lng <= 93.0:
                return (lng, lat)
        except ValueError:
            pass

    # 2. Google Maps @23.45,90.87
    m_at = re.search(r'@([0-9.-]+),([0-9.-]+)', text)
    if m_at:
        try:
            lat, lng = float(m_at.group(1)), float(m_at.group(2))
            if 20.0 <= lat <= 27.0 and 88.0 <= lng <= 93.0:
                return (lng, lat)
        except ValueError:
            pass

    # 3. Standard 'lat, lng' or 'lng, lat'
    if "," in text:
        try:
            parts = text.split(",")
            p0 = float(parts[0].strip())
            p1 = float(parts[1].strip())
            if 20.0 <= p0 <= 27.0 and 88.0 <= p1 <= 93.0:
                return (p1, p0)
            if 20.0 <= p1 <= 27.0 and 88.0 <= p0 <= 93.0:
                return (p0, p1)
        except ValueError:
            pass

    return None


def parse_coordinates(item: BridgeAcquisition | CulvertAcquisition) -> Tuple[float, float, bool]:
    """
    Extracts valid (lng, lat, is_exact_gps) for GeoJSON coordinates.
    Checks explicit GPS fields, map links, and falls back to the 64-division centroid table
    with a deterministic micro-offset so multiple un-geotagged drafts in the same division do not stack identically.
    """
    candidates = [
        getattr(item, "location_lat_lng", None),
        getattr(item, "location_google_map_link", None),
        getattr(item, "bms_lat_lng", None),
        getattr(item, "bms_google_map_link", None),
        getattr(item, "reference_benchmark_lat_lng", None),
        getattr(item, "reference_benchmark_map_link", None),
        getattr(item, "location_chainage_gps_text", None),
        getattr(item, "location_chainage_lrp_gps", None),
    ]
    for c in candidates:
        parsed = _extract_lat_lng_from_text(c)
        if parsed:
            return (parsed[0], parsed[1], True)

    # Division centroid fallback for newly initialized drafts before survey GPS entry
    base_lng, base_lat = (90.4125, 23.8103)
    if getattr(item, "division", None) and item.division.name:
        div_clean = item.division.name.strip().lower()
        if div_clean in DIVISION_CENTROIDS:
            base_lng, base_lat = DIVISION_CENTROIDS[div_clean]
        else:
            for key, coords in DIVISION_CENTROIDS.items():
                if key in div_clean:
                    base_lng, base_lat = coords
                    break

    # Deterministic slight offset (~150m grid) so multiple drafts in one division remain distinct on hover
    item_id = getattr(item, "id", 0) or 0
    is_culvert = hasattr(item, "culvert_name")
    angle_idx = (item_id * 7 + (3 if is_culvert else 0)) % 12
    ring = 1 + ((item_id % 3) * 0.5)
    import math
    offset_lng = math.cos(angle_idx * math.pi / 6.0) * 0.0022 * ring
    offset_lat = math.sin(angle_idx * math.pi / 6.0) * 0.0022 * ring

    return (round(base_lng + offset_lng, 6), round(base_lat + offset_lat, 6), False)


def resolve_desc_public_base_url(request: Optional[Request] = None) -> str:
    """Determines the external/public RHD DESC base URL for browser deep-links from Webmap."""
    explicit = os.getenv("DESC_PUBLIC_URL", "").strip().rstrip("/")
    if explicit:
        return explicit

    if request is not None:
        fwd_host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
        fwd_proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
        if fwd_host:
            if "localhost" in fwd_host or "127.0.0.1" in fwd_host:
                return f"{fwd_proto}://{fwd_host}".rstrip("/")
            if "rhdbridge.com" in fwd_host:
                return f"https://{fwd_host}".rstrip("/")

    wm = (settings.WEBMAP_BASE_URL or "").strip().rstrip("/")
    if "webmap.rhdbridge.com" in wm:
        return wm.replace("webmap.rhdbridge.com", "acqform.rhdbridge.com")
    return "https://acqform.rhdbridge.com"


@router.post("/auth-verify")
def verify_webmap_desc_credentials(req: WebmapAuthVerifyRequest, db: Session = Depends(get_db)):
    """
    Allows RHD Webmap to authenticate any active RHD DESC officer account
    (Supreme, Webmaster, Bridge Design Divisions 1/2/3, Circle/Zone leaders, and Field Divisions)
    and returns their authorized spatial scope for the Webmap Demands layers.
    """
    uname = (req.username or "").strip()
    pwd = req.password or ""
    if not uname or not pwd:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    user = db.query(User).filter(User.username == uname).first()
    if not user or not user.is_active or not verify_password(pwd, user.hashed_password):
        raise HTTPException(status_code=401, detail="Invalid credentials")

    role = (user.role or "").upper()
    div_name = user.division.name if user.division else None
    circle_name = user.circle.name if user.circle else (user.division.circle.name if user.division and user.division.circle else None)
    zone_name = user.zone.name if user.zone else (user.circle.zone.name if user.circle and user.circle.zone else None)

    # Determine Webmap layer visibility scope
    webmap_role = role
    bdd_division = None
    field_division_id = None
    field_circle_id = None
    field_zone_id = None

    if role in (settings.ROLE_SUPREME, settings.ROLE_WEBMASTER, settings.ROLE_BDC_SE, settings.ROLE_BMW_ACE):
        # Full national visibility across all 3 Bridge Design Divisions
        webmap_role = "WEBMASTER"
        bdd_division = None
    elif role in (settings.ROLE_BDD_EE, settings.ROLE_BDD_SDE):
        bdd_num = resolve_bdd_number_from_division(user.division)
        if not bdd_num:
            uname_l = uname.lower()
            if "bdd2" in uname_l or "2" in uname_l:
                bdd_num = 2
            elif "bdd3" in uname_l or "3" in uname_l:
                bdd_num = 3
            else:
                bdd_num = 1
        webmap_role = f"BDD_{bdd_num}"
        bdd_division = bdd_num
    else:
        # Field Division / Circle / Zone Engineer: vested BDD layers filtered to their territorial jurisdiction
        vested_div = get_vested_design_division(
            db,
            zone_id=user.office_zone_id,
            circle_id=user.office_circle_id,
            division_id=user.office_division_id
        )
        bdd_division = resolve_bdd_number_from_division(vested_div) or 1
        if role in (settings.ROLE_FIELD_SAE, settings.ROLE_FIELD_SDE, settings.ROLE_FIELD_EE):
            webmap_role = "FIELD_DIVISION"
            field_division_id = user.office_division_id
        elif role == settings.ROLE_FIELD_SE:
            webmap_role = "FIELD_CIRCLE"
            field_circle_id = user.office_circle_id
        elif role == settings.ROLE_FIELD_ACE:
            webmap_role = "FIELD_ZONE"
            field_zone_id = user.office_zone_id

    return {
        "status": "AUTHENTICATED",
        "username": user.username,
        "full_name": user.full_name,
        "designation": user.designation,
        "desc_role": role,
        "role": webmap_role,
        "bdd_division": bdd_division,
        "field_division_id": field_division_id,
        "field_division_name": div_name,
        "field_circle_id": field_circle_id,
        "field_circle_name": circle_name,
        "field_zone_id": field_zone_id,
        "field_zone_name": zone_name,
    }


@router.get("/layers")
def get_webmap_layers_catalog():
    """
    Returns layer metadata for the Webmap portal under the 'Demands' tab.
    Nine distinct layers: 3 per Bridge Design Division (1, 2, and 3)
    covering Demand, Processing, and Delivered.
    """
    layers = []
    bdd_configs = [
        (1, "Design Division-1"),
        (2, "Design Division-2"),
        (3, "Design Division-3")
    ]
    stage_configs = [
        ("Demand", STAGE_DEMAND, COLOR_DEMAND),
        ("Processing", STAGE_PROCESSING, COLOR_PROCESSING),
        ("Delivered", STAGE_DELIVERED, COLOR_DELIVERED)
    ]

    for bdd_num, bdd_name in bdd_configs:
        for stage_title, stage_slug, color in stage_configs:
            layer_name = f"{stage_title} ({bdd_name})"
            table_slug = f"demand_bdd_{bdd_num}_{stage_slug}"
            layers.append({
                "filename": f"{table_slug}.geojson",
                "name": layer_name,
                "table": table_slug,
                "tab": "Demands",
                "show_first": (stage_slug == STAGE_DEMAND),
                "type": "Vector",
                "datatype": "Demands",
                "transparency": None,
                "color": color,
                "bdd_division": bdd_num,
                "stage": stage_slug,
                "classify_with": "field_division",
                "search_on": "[field_division, Division], [code, Tracking Code], [name, Structure Name], [road_name, Road], [structure_type, Type]",
                "map_from_legends": True
            })

    return layers


@router.get("/geojson/{layer_table}")
def get_webmap_layer_geojson(
    layer_table: str,
    request: Request,
    include_examples: bool = Query(False, description="Include EX-BRG-* and EX-CLV-* reference examples"),
    field_division_id: Optional[int] = Query(None, description="Optional filter by originating RHD field division ID"),
    field_circle_id: Optional[int] = Query(None, description="Optional filter by originating RHD circle ID"),
    field_zone_id: Optional[int] = Query(None, description="Optional filter by originating RHD zone ID"),
    db: Session = Depends(get_db)
):
    """
    Constructs GeoJSON FeatureCollection for a specific layer table.
    Format: demand_bdd_{bdd_num}_{stage}
    Example: demand_bdd_1_demand, demand_bdd_2_processing, demand_bdd_3_delivered
    """
    m = re.match(r"^demand_bdd_([123])_(demand|processing|delivered)$", layer_table.lower())
    if not m:
        raise HTTPException(status_code=400, detail=f"Invalid demand layer table name: {layer_table}")

    target_bdd = int(m.group(1))
    target_stage = m.group(2)

    color_map = {
        STAGE_DEMAND: COLOR_DEMAND,
        STAGE_PROCESSING: COLOR_PROCESSING,
        STAGE_DELIVERED: COLOR_DELIVERED
    }
    layer_color = color_map.get(target_stage, COLOR_DEMAND)
    desc_base = resolve_desc_public_base_url(request)

    bridge_q = db.query(BridgeAcquisition)
    culvert_q = db.query(CulvertAcquisition)

    if field_division_id is not None:
        bridge_q = bridge_q.filter(BridgeAcquisition.division_id == field_division_id)
        culvert_q = culvert_q.filter(CulvertAcquisition.division_id == field_division_id)
    elif field_circle_id is not None:
        bridge_q = bridge_q.filter(BridgeAcquisition.circle_id == field_circle_id)
        culvert_q = culvert_q.filter(CulvertAcquisition.circle_id == field_circle_id)
    elif field_zone_id is not None:
        bridge_q = bridge_q.filter(BridgeAcquisition.zone_id == field_zone_id)
        culvert_q = culvert_q.filter(CulvertAcquisition.zone_id == field_zone_id)

    bridges = bridge_q.order_by(desc(BridgeAcquisition.updated_at)).all()
    culverts = culvert_q.order_by(desc(CulvertAcquisition.updated_at)).all()

    features = []

    def process_item(item, acq_type: str):
        if not include_examples and is_reference_example_code(item.code):
            return

        bdd = get_item_bdd_division(item, db)
        if bdd != target_bdd:
            return

        stage = resolve_demand_stage(item)
        if stage != target_stage:
            return

        lng, lat, is_exact_gps = parse_coordinates(item)

        # Cross-reference NAS demand manifest if available
        nas_json_data = nas_storage.get_demand_json(item) or {}
        road_info = nas_json_data.get("road_network") or {}
        attachments = nas_json_data.get("attachments") or []

        road_name = (
            road_info.get("road_name")
            or getattr(item, "road_name", None)
            or (item.road.road_name if getattr(item, "road", None) else "RHD Road Network")
        )
        road_num = (
            road_info.get("road_number")
            or (item.road.road_number if getattr(item, "road", None) else None)
        )
        if road_num and road_name and road_num not in road_name:
            display_road = f"{road_num}: {road_name}"
        else:
            display_road = road_name or "RHD Road Network"

        chainage_text = (
            road_info.get("chainage_text")
            or getattr(item, "location_chainage_gps_text", None)
            or getattr(item, "location_chainage_lrp_gps", None)
            or (
                f"Ch {int(item.chainage_km)}+{int(item.chainage_m or 0):03d}"
                if getattr(item, "chainage_km", None) is not None
                else "Chainage Pending"
            )
        )

        structure_name = (
            getattr(item, "bridge_name", None)
            or getattr(item, "culvert_name", None)
            or f"Proposed {acq_type.title()} ({item.code})"
        )

        structure_subtype = (
            getattr(item, "proposed_bridge_type", None)
            or getattr(item, "proposed_new_sub_type", None)
            or getattr(item, "proposed_culvert_category", None)
            or getattr(item, "existing_culvert_type", None)
            or acq_type.title()
        )

        proposed_len = (
            getattr(item, "proposed_bridge_length_m", None)
            or getattr(item, "proposed_total_length_m", None)
            or getattr(item, "total_length_m", None)
        )
        length_display = f"{proposed_len:g} m" if isinstance(proposed_len, (int, float)) else "Pending Survey"

        river_or_canal = getattr(item, "river_channel_name", None) or (
            "Haor / Cross-Drainage" if getattr(item, "is_haor_area", "No") == "Yes" else "Cross-Drainage Channel"
        )

        div_name = item.division.name if item.division else "Unassigned Division"
        circle_name = (
            item.circle.name
            if item.circle
            else (item.division.circle.name if item.division and item.division.circle else "Unassigned Circle")
        )
        zone_name = (
            item.zone.name
            if item.zone
            else (item.circle.zone.name if item.circle and item.circle.zone else "Unassigned Zone")
        )

        # Relative proxy preview URL (resolved seamlessly through Webmap's backend proxy in both local & prod)
        # and full deep-link URL into the RHD DESC acquisition form workspace
        preview_url = f"/api/demands/preview/{acq_type.lower()}/{item.id}"
        desc_form_url = f"{desc_base}/acquisitions/{acq_type.lower()}/{item.id}"
        coord_accuracy = "Surveyed GPS" if is_exact_gps else f"{div_name} Division Centroid (Approx.)"

        # Note: Webmap's app.js keys parser strictly requires:
        #   [field(=>{type:..., format:...}, Link Text, target, modalId=>), Row Label]
        # Place DESC links near the top so they are always visible immediately on hover
        keys_spec = (
            "[name, Structure Name], "
            "[code, Tracking Code], "
            "[field_division, Field Division], "
            "[desc_dossier_url(=>{type:link, format:weblink}, Open Form in RHD DESC, newtab=>), Form Data], "
            "[preview_url(=>{type:file, format:html}, Preview Demand Dossier, imodal, iframe-modal=>), Quick Preview], "
            "[road_name, Road], "
            "[chainage, Chainage], "
            "[structure_subtype, Structure Type], "
            "[proposed_length, Proposed Length], "
            "[river_channel, River / Channel], "
            "[stage_label, Pipeline Stage], "
            "[design_division, Vested Design Office], "
            "[workflow_label, Workflow Status], "
            "[borehole_count, Boreholes], "
            "[coord_source, Location Precision]"
        )

        wf_clean = (item.workflow_status or "DRAFT_FIELD").replace("_", " ").title()

        feature = {
            "type": "Feature",
            "id": f"{acq_type}_{item.id}",
            "geometry": {
                "type": "Point",
                "coordinates": [lng, lat]
            },
            "properties": {
                "id": item.id,
                "name": structure_name,
                "title": structure_name,
                "code": item.code,
                "tracking_code": item.code,
                "acquisition_type": acq_type,
                "structure_type": acq_type.upper(),
                "structure_subtype": structure_subtype,
                "proposed_length": length_display,
                "river_channel": river_or_canal,
                "structure_color": "#112047" if acq_type.lower() == "bridge" else "#1c508c",
                "design_division": f"Bridge Design Division-{target_bdd}",
                "field_division": div_name,
                "division": div_name,
                "field_circle": circle_name,
                "field_zone": zone_name,
                "road_name": display_road,
                "chainage": chainage_text,
                "stage": target_stage.title(),
                "stage_label": f"{target_stage.title()} ({acq_type.title()})",
                "workflow_status": item.workflow_status,
                "workflow_label": wf_clean,
                "current_holder_role": item.current_holder_role,
                "design_execution_state": getattr(item, "design_execution_state", "NOT_STARTED"),
                "borehole_count": getattr(item, "total_borehole_count", 0) or 0,
                "attachments_count": len(attachments),
                "is_exact_gps": is_exact_gps,
                "coord_source": coord_accuracy,
                "color": layer_color,
                "f_class_color": layer_color,
                "preview_url": preview_url,
                "adds_dossier_url": desc_form_url,
                "desc_dossier_url": desc_form_url,
                "keys": keys_spec
            }
        }
        features.append(feature)

    for b in bridges:
        process_item(b, "BRIDGE")
    for c in culverts:
        process_item(c, "CULVERT")

    return {
        "type": "FeatureCollection",
        "features": features
    }


@router.get("/lookup/{code}")
def lookup_demand_point_by_code(code: str, request: Request, db: Session = Depends(get_db)):
    """
    Resolves a bridge or culvert tracking code (e.g. MIS-BRG-2026-00001) to its exact
    Webmap Demands layer table, coordinates, BDD division, and deep-link URLs.
    """
    clean_code = (code or "").strip()
    item = db.query(BridgeAcquisition).filter(BridgeAcquisition.code.ilike(clean_code)).first()
    acq_type = "BRIDGE"
    if not item:
        item = db.query(CulvertAcquisition).filter(CulvertAcquisition.code.ilike(clean_code)).first()
        acq_type = "CULVERT"

    if not item:
        raise HTTPException(status_code=404, detail=f"No initialized bridge or culvert found for code '{clean_code}'")

    bdd_num = get_item_bdd_division(item, db)
    stage = resolve_demand_stage(item)
    lng, lat, is_exact = parse_coordinates(item)
    desc_base = resolve_desc_public_base_url(request)

    return {
        "id": item.id,
        "code": item.code,
        "acquisition_type": acq_type,
        "name": getattr(item, "bridge_name", None) or getattr(item, "culvert_name", None) or item.code,
        "bdd_division": bdd_num,
        "stage": stage,
        "layer_table": f"demand_bdd_{bdd_num}_{stage}",
        "lat": lat,
        "lng": lng,
        "is_exact_gps": is_exact,
        "field_division": item.division.name if item.division else None,
        "desc_dossier_url": f"{desc_base}/acquisitions/{acq_type.lower()}/{item.id}",
        "preview_url": f"/api/demands/preview/{acq_type.lower()}/{item.id}"
    }


@router.get("/preview/{acq_type}/{id}", response_class=HTMLResponse)
def get_demand_iframe_preview(
    acq_type: str,
    id: int,
    request: Request,
    desc_base: Optional[str] = Query(None, description="Optional public RHD DESC origin override"),
    db: Session = Depends(get_db)
):
    """
    Generates a high-fidelity, responsive HTML preview page tailored for
    embedding inside Webmap's modal iframe, complete with the 'Open Form in RHD DESC'
    action button at the top.
    """
    acq_type_upper = acq_type.upper()
    if acq_type_upper == "BRIDGE":
        item = db.query(BridgeAcquisition).filter(BridgeAcquisition.id == id).first()
    elif acq_type_upper == "CULVERT":
        item = db.query(CulvertAcquisition).filter(CulvertAcquisition.id == id).first()
    else:
        raise HTTPException(status_code=400, detail="Invalid structure type")

    if not item:
        raise HTTPException(status_code=404, detail="Demand record not found")

    bdd_num = get_item_bdd_division(item, db)
    stage = resolve_demand_stage(item)
    lng, lat, is_exact_gps = parse_coordinates(item)
    nas_data = nas_storage.get_demand_json(item) or {}
    attachments = nas_data.get("attachments") or []

    stage_badge_colors = {
        STAGE_DEMAND: (COLOR_DEMAND, "#ffffff", "Initial Demand / Field Survey"),
        STAGE_PROCESSING: (COLOR_PROCESSING, "#ffffff", "Design Preparation & Modeling"),
        STAGE_DELIVERED: (COLOR_DELIVERED, "#ffffff", "Completed Design Package Delivered")
    }
    bg_color, text_color, stage_label = stage_badge_colors.get(stage, (COLOR_DEMAND, "#fff", "Demand"))

    resolved_base = (desc_base or "").strip().rstrip("/") or resolve_desc_public_base_url(request)
    desc_full_url = f"{resolved_base}/acquisitions/{acq_type_upper.lower()}/{item.id}"

    structure_name = (
        getattr(item, "bridge_name", None)
        or getattr(item, "culvert_name", None)
        or f"Proposed {acq_type_upper.title()} ({item.code})"
    )
    road_name = (
        getattr(item, "road_name", None)
        or (item.road.road_name if getattr(item, "road", None) else "RHD Road Network")
    )
    road_num = item.road.road_number if getattr(item, "road", None) else None
    if road_num and road_name and road_num not in road_name:
        road_display = f"{road_num} — {road_name}"
    else:
        road_display = road_name

    chainage = (
        getattr(item, "location_chainage_gps_text", None)
        or getattr(item, "location_chainage_lrp_gps", None)
        or (
            f"Ch {int(item.chainage_km)}+{int(item.chainage_m or 0):03d}"
            if getattr(item, "chainage_km", None) is not None
            else "Not Specified"
        )
    )

    div_name = item.division.name if item.division else "Field Division"
    circle_name = item.circle.name if item.circle else (item.division.circle.name if item.division and item.division.circle else "")
    zone_name = item.zone.name if item.zone else (item.circle.zone.name if item.circle and item.circle.zone else "")
    jurisdiction_str = " › ".join([p for p in [zone_name, circle_name, div_name] if p])

    if acq_type_upper == "BRIDGE":
        struct_type_val = getattr(item, "proposed_bridge_type", None) or "PC Girder Bridge"
        length_val = f"{item.proposed_bridge_length_m:g} m" if getattr(item, "proposed_bridge_length_m", None) else "Not Specified"
        span_val = getattr(item, "proposed_span_arrangement_m", None) or getattr(item, "existing_span_arrangement", None) or "Not Specified"
        channel_val = getattr(item, "river_channel_name", None) or "None / Land Span"
    else:
        struct_type_val = getattr(item, "proposed_new_sub_type", None) or getattr(item, "proposed_culvert_category", None) or "RCC Box Culvert"
        clv_len = getattr(item, "proposed_total_length_m", None) or getattr(item, "total_length_m", None)
        length_val = f"{clv_len:g} m" if clv_len else "Not Specified"
        vents = getattr(item, "proposed_no_of_vent", None) or getattr(item, "no_of_vent", None)
        vent_len = getattr(item, "proposed_length_each_vent_m", None) or getattr(item, "length_of_each_vent_m", None)
        span_val = f"{vents} Vent(s) × {vent_len} m" if (vents and vent_len) else (f"{vents} Vent(s)" if vents else "Not Specified")
        channel_val = "Haor Basin Cross-Drainage" if getattr(item, "is_haor_area", "No") == "Yes" else "Cross-Drainage Channel"

    hfl_val = f"{item.highest_flood_level_hfl} m" if getattr(item, "highest_flood_level_hfl", None) is not None else "N/A"
    shwl_val = f"{item.standard_high_water_level_shwl} m" if getattr(item, "standard_high_water_level_shwl", None) is not None else "N/A"
    lwl_val = f"{item.lowest_water_level_lwl} m" if getattr(item, "lowest_water_level_lwl", None) is not None else "N/A"
    bh_count = getattr(item, "total_borehole_count", 0) or 0
    coord_text = f"{lat:.6f}, {lng:.6f}" + (" (Surveyed GPS)" if is_exact_gps else " (Division Centroid)")

    attachments_html = (
        "".join([
            f'<div class="att-item">'
            f'<span><strong>{a.get("slot_code")}:</strong> {a.get("file_name")}</span>'
            f'<a class="att-link" href="{resolved_base}/api/attachments/{a.get("id")}/download" target="_blank" rel="noopener noreferrer">View / Download</a>'
            f'</div>'
            for a in attachments
        ])
        if attachments
        else '<p style="font-size:12px; color:#64748b;">No survey documents uploaded yet.</p>'
    )

    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{item.code} — RHD DESC Demand Dossier</title>
  <style>
    :root {{
      --navy: #112047;
      --denim: #1c508c;
      --steelblue: #3699c2;
      --arctic-ice: #95d4e5;
      --arctic-wash: #e7f0f5;
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: 'Outfit', 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
      background: #f1f6fa;
      color: #0f172a;
      line-height: 1.5;
      padding: 20px;
    }}
    .header-bar {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 16px;
      background: #ffffff;
      padding: 16px 20px;
      border-radius: 12px;
      border: 1px solid #cbdbe8;
      box-shadow: 0 4px 14px rgba(17, 32, 71, 0.06);
      margin-bottom: 16px;
      position: sticky;
      top: 0;
      z-index: 50;
    }}
    .header-title-group {{
      display: flex;
      flex-direction: column;
      gap: 3px;
    }}
    .code-badge {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      font-family: 'JetBrains Mono', Consolas, monospace;
      font-size: 12.5px;
      font-weight: 700;
      color: var(--denim);
    }}
    .structure-title {{
      font-size: 18px;
      font-weight: 800;
      color: var(--navy);
    }}
    .action-btn {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      background: var(--navy);
      color: #ffffff;
      padding: 10px 18px;
      border-radius: 8px;
      text-decoration: none;
      font-weight: 700;
      font-size: 13px;
      transition: all 0.2s ease;
      box-shadow: 0 2px 8px rgba(17, 32, 71, 0.22);
    }}
    .action-btn:hover {{
      background: var(--denim);
      transform: translateY(-1px);
    }}
    .badges-row {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-bottom: 16px;
    }}
    .pill {{
      display: inline-flex;
      align-items: center;
      padding: 4px 10px;
      border-radius: 6px;
      font-size: 11.5px;
      font-weight: 700;
    }}
    .pill-stage {{
      background: {bg_color};
      color: {text_color};
    }}
    .pill-office {{
      background: #e7f0f5;
      color: var(--navy);
      border: 1px solid #b9d4e5;
    }}
    .pill-status {{
      background: #ffffff;
      color: #334155;
      border: 1px solid #cbd5e1;
    }}
    .grid-card {{
      background: #ffffff;
      border-radius: 12px;
      border: 1px solid #d8e4ee;
      padding: 16px 18px;
      margin-bottom: 14px;
      box-shadow: 0 2px 8px rgba(17, 32, 71, 0.03);
    }}
    .card-title {{
      font-size: 12.5px;
      font-weight: 800;
      color: var(--navy);
      text-transform: uppercase;
      letter-spacing: 0.5px;
      margin-bottom: 12px;
      padding-bottom: 6px;
      border-bottom: 1px solid #eef3f7;
    }}
    .data-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
      gap: 10px;
    }}
    .data-item {{
      background: #f8fbfd;
      padding: 9px 12px;
      border-radius: 8px;
      border: 1px solid #e6eff5;
    }}
    .data-label {{
      font-size: 10.5px;
      font-weight: 700;
      color: #5b6b7a;
      text-transform: uppercase;
    }}
    .data-value {{
      font-size: 13px;
      font-weight: 700;
      color: #0f172a;
      margin-top: 2px;
    }}
    .attachments-list {{
      display: flex;
      flex-direction: column;
      gap: 8px;
    }}
    .att-item {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 8px 12px;
      background: #f8fbfd;
      border: 1px solid #dce7f0;
      border-radius: 8px;
      font-size: 12px;
    }}
    .att-link {{
      color: var(--denim);
      font-weight: 700;
      text-decoration: none;
    }}
    .att-link:hover {{
      text-decoration: underline;
    }}
  </style>
</head>
<body>
  <div class="header-bar">
    <div class="header-title-group">
      <span class="code-badge">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><rect width="18" height="18" x="3" y="3" rx="2"/><path d="m9 12 2 2 4-4"/></svg>
        {item.code}
      </span>
      <h2 class="structure-title">{structure_name}</h2>
    </div>
    <a href="{desc_full_url}" target="_blank" rel="noopener noreferrer" class="action-btn">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
      Open Form in RHD DESC
    </a>
  </div>

  <div class="badges-row">
    <span class="pill" style="background: {'#112047' if acq_type_upper == 'BRIDGE' else '#1c508c'}; color: #ffffff;">{acq_type_upper}</span>
    <span class="pill pill-stage">{stage_label}</span>
    <span class="pill pill-office">Bridge Design Division-{bdd_num}</span>
    <span class="pill pill-office">{div_name} Division</span>
    <span class="pill pill-status">Workflow: {(item.workflow_status or 'DRAFT_FIELD').replace('_', ' ')}</span>
  </div>

  <div class="grid-card">
    <div class="card-title">Geographic &amp; Highway Alignment</div>
    <div class="data-grid">
      <div class="data-item"><div class="data-label">Road Identification</div><div class="data-value">{road_display}</div></div>
      <div class="data-item"><div class="data-label">Chainage</div><div class="data-value">{chainage}</div></div>
      <div class="data-item"><div class="data-label">Coordinates (Lat, Lng)</div><div class="data-value">{coord_text}</div></div>
      <div class="data-item"><div class="data-label">RHD Jurisdiction</div><div class="data-value">{jurisdiction_str}</div></div>
    </div>
  </div>

  <div class="grid-card">
    <div class="card-title">Engineering &amp; Hydraulic Acquisition Data</div>
    <div class="data-grid">
      <div class="data-item"><div class="data-label">Structure Type</div><div class="data-value">{struct_type_val}</div></div>
      <div class="data-item"><div class="data-label">Proposed Length</div><div class="data-value">{length_val}</div></div>
      <div class="data-item"><div class="data-label">Span / Vent Config</div><div class="data-value">{span_val}</div></div>
      <div class="data-item"><div class="data-label">River / Channel</div><div class="data-value">{channel_val}</div></div>
      <div class="data-item"><div class="data-label">HFL / SHWL / LWL</div><div class="data-value">{hfl_val} / {shwl_val} / {lwl_val}</div></div>
      <div class="data-item"><div class="data-label">Geotechnical Boreholes</div><div class="data-value">{bh_count} Logged</div></div>
    </div>
  </div>

  <div class="grid-card">
    <div class="card-title">Staged Survey &amp; Design Documents ({len(attachments)})</div>
    <div class="attachments-list">
      {attachments_html}
    </div>
  </div>
</body>
</html>
"""
    return HTMLResponse(content=html_content)
