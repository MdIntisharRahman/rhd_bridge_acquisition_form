import os
import re
import json
import logging
from sqlalchemy import text, func
from sqlalchemy.orm import Session
from backend.database import engine, SessionLocal, Base
from backend.models import (
    User, RhdZone, RhdCircle, RhdDivision, RoadType, Road,
    BridgeAcquisition, CulvertAcquisition, WorkflowAuditLog
)
from backend.auth import get_password_hash
from backend.config import settings
from backend.jurisdiction import get_vested_design_division

logger = logging.getLogger("rhd_adds.seed")

def seed_database(seed_file_path: str = None):
    Base.metadata.create_all(bind=engine)
    db: Session = SessionLocal()

    if not seed_file_path:
        seed_file_path = os.path.join(os.path.dirname(__file__), "rhd_master_hierarchy_seed.json")
        if not os.path.exists(seed_file_path):
            seed_file_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "rhd_master_hierarchy_seed.json")

    logger.info("Checking RHD master hierarchy seed from %s", seed_file_path)
    if not os.path.exists(seed_file_path):
        logger.error("Seed file not found at %s", seed_file_path)
        db.close()
        return

    with open(seed_file_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    # 1. Seed Road Types
    road_type_map = {}
    for rt in data.get("road_types", []):
        existing = db.query(RoadType).filter(RoadType.code == rt["code"]).first()
        if not existing:
            existing = RoadType(code=rt["code"], name=rt["name"], description=rt.get("description"))
            db.add(existing)
            db.flush()
        road_type_map[rt["code"]] = existing.id

    # 2. Seed Zones, Circles, Divisions (Synchronizing exact hierarchy)
    division_map = {}
    valid_circle_ids = set()
    valid_div_ids = set()

    # Preempt UNIQUE constraint collisions during renumbering by temporarily prefixing existing codes
    db.execute(text("UPDATE rhd_divisions SET code = 'TMP_' || id || '_' || code WHERE code NOT LIKE 'TMP_%'"))
    db.execute(text("UPDATE rhd_circles SET code = 'TMP_' || id || '_' || code WHERE code NOT LIKE 'TMP_%' AND code != 'CIR_BDC'"))
    db.flush()

    for z in data.get("zones", []):
        zone_obj = db.query(RhdZone).filter(RhdZone.code == z["code"]).first()
        if not zone_obj:
            zone_obj = RhdZone(code=z["code"], name=z["name"])
            db.add(zone_obj)
            db.flush()
        else:
            zone_obj.name = z["name"]

        for c in z.get("circles", []):
            circle_obj = db.query(RhdCircle).filter(
                RhdCircle.name == c["name"],
                RhdCircle.zone_id == zone_obj.id
            ).first()
            if not circle_obj:
                circle_obj = db.query(RhdCircle).filter(RhdCircle.code == c["code"]).first()
            if not circle_obj:
                circle_obj = RhdCircle(code=c["code"], name=c["name"], zone_id=zone_obj.id)
                db.add(circle_obj)
                db.flush()
            else:
                circle_obj.code = c["code"]
                circle_obj.name = c["name"]
                circle_obj.zone_id = zone_obj.id
                db.flush()
            valid_circle_ids.add(circle_obj.id)

            for d in c.get("divisions", []):
                div_obj = db.query(RhdDivision).filter(
                    RhdDivision.name == d["name"],
                    RhdDivision.circle_id == circle_obj.id
                ).first()
                if not div_obj:
                    div_obj = db.query(RhdDivision).filter(RhdDivision.name == d["name"]).first()
                if not div_obj:
                    div_obj = RhdDivision(code=d["code"], name=d["name"], circle_id=circle_obj.id)
                    db.add(div_obj)
                    db.flush()
                else:
                    div_obj.code = d["code"]
                    div_obj.name = d["name"]
                    div_obj.circle_id = circle_obj.id
                    db.flush()
                division_map[d["name"]] = div_obj.id
                valid_div_ids.add(div_obj.id)

    # Prune stale divisions not in the 64-field/4-tech master seed
    stale_divs = db.query(RhdDivision).filter(~RhdDivision.id.in_(valid_div_ids)).all()
    for s_div in stale_divs:
        db.query(User).filter(User.office_division_id == s_div.id).delete()
        db.delete(s_div)
    db.flush()

    # Prune stale circles
    stale_circles = db.query(RhdCircle).filter(~RhdCircle.id.in_(valid_circle_ids)).all()
    for s_circ in stale_circles:
        db.delete(s_circ)
    db.flush()

    # 3. Seed Roads (Clean 967 Deduplicated National, Regional, and Zilla Roads Network from rhd_road_name_catalog_code.csv)
    valid_road_numbers = set()
    seed_roads_list = []
    for r in data.get("roads", []):
        r_num = (r.get("road_number") or "").strip()
        if not r_num or "BBA" in r_num:
            continue
        if r_num in valid_road_numbers:
            continue
        valid_road_numbers.add(r_num)
        seed_roads_list.append(r)

    # 3.1. Clean up stale, legacy non-hyphenated, or BBA roads not in the active 967 catalog
    stale_roads = db.query(Road).filter(~Road.road_number.in_(valid_road_numbers) | Road.road_number.ilike("%BBA%")).all()
    for sr in stale_roads:
        db.query(BridgeAcquisition).filter(BridgeAcquisition.road_id == sr.id).update({"road_id": None})
        db.query(CulvertAcquisition).filter(CulvertAcquisition.road_id == sr.id).update({"road_id": None})
        db.delete(sr)
    db.flush()

    # 3.2. Deduplicate any duplicate rows that might already share the same road_number in existing DB
    duplicate_road_groups = (
        db.query(Road.road_number)
        .filter(Road.road_number.in_(valid_road_numbers))
        .group_by(Road.road_number)
        .having(func.count(Road.id) > 1)
        .all()
    )
    for (dup_code,) in duplicate_road_groups:
        dup_rows = db.query(Road).filter(Road.road_number == dup_code).order_by(Road.id.asc()).all()
        keeper = dup_rows[0]
        for extra in dup_rows[1:]:
            db.query(BridgeAcquisition).filter(BridgeAcquisition.road_id == extra.id).update({"road_id": keeper.id})
            db.query(CulvertAcquisition).filter(CulvertAcquisition.road_id == extra.id).update({"road_id": keeper.id})
            db.delete(extra)
    db.flush()

    # 3.3. Insert or update the 967 roads strictly once
    for r in seed_roads_list:
        r_num = r["road_number"].strip()
        r_type_id = road_type_map.get(r.get("road_type_code", "N"), 1)
        target_div_name = r.get("division_name")
        if target_div_name == "Cumilla":
            target_div_name = "Comilla"
        elif target_div_name == "Chattogram South":
            target_div_name = "Chattogram"
        elif target_div_name == "Coxsbazar":
            target_div_name = "Cox's Bazar"
        div_id = division_map.get(target_div_name)

        existing = db.query(Road).filter(Road.road_number == r_num).first()
        if not existing:
            new_road = Road(
                road_type_id=r_type_id,
                road_number=r_num,
                road_name=r["road_name"],
                division_id=div_id,
                length_km=r.get("length_km", 0.0)
            )
            db.add(new_road)
        else:
            existing.road_name = r["road_name"]
            existing.road_type_id = r_type_id
            if r.get("length_km"):
                existing.length_km = r.get("length_km")
            if not existing.division_id and div_id:
                existing.division_id = div_id
    db.flush()

    # 4. Seed Users (Strict Singleton Supreme verification & Hierarchy Linking)
    user_map = {}
    default_password_hash = get_password_hash("rhd123")
    
    # Pre-fetch Design Divisions and Dhaka hierarchy for exact linkage
    bdd_div_1 = db.query(RhdDivision).filter(RhdDivision.name.ilike("%Bridge Design Division-1%")).first() or \
                db.query(RhdDivision).filter(RhdDivision.code.in_(["BDD_1", "DIV_065", "DIV_072"])).first()
    bdd_div_2 = db.query(RhdDivision).filter(RhdDivision.name.ilike("%Bridge Design Division-2%")).first() or \
                db.query(RhdDivision).filter(RhdDivision.code.in_(["BDD_2", "DIV_066", "DIV_073"])).first()
    bdd_div_3 = db.query(RhdDivision).filter(RhdDivision.name.ilike("%Bridge Design Division-3%")).first() or \
                db.query(RhdDivision).filter(RhdDivision.code.in_(["BDD_3", "DIV_067", "DIV_074"])).first()

    dhaka_div = db.query(RhdDivision).filter(RhdDivision.name == "Dhaka").first() or \
                db.query(RhdDivision).filter(RhdDivision.name.ilike("%Dhaka%")).first()
    dhaka_circle = dhaka_div.circle if dhaka_div else None
    dhaka_zone = dhaka_circle.zone if dhaka_circle else None

    bdc_circle = bdd_div_1.circle if bdd_div_1 else db.query(RhdCircle).filter(RhdCircle.name.ilike("%Bridge Design Circle%")).first()

    design_user_map = {
        "ee_bdd1": bdd_div_1,
        "sde_bdd1": bdd_div_1,
        "ee_bdd2": bdd_div_2,
        "sde_bdd2": bdd_div_2,
        "ee_bdd3": bdd_div_3,
        "sde_bdd3": bdd_div_3,
    }

    # Unified Design Division passwords (identical across RHD DESC and RHD Webmap)
    unified_bdd_passwords = {
        "ee_bdd1": "ee_bdd1_rhd_bridge_2026",
        "sde_bdd1": "sde_bdd1_rhd_bridge_2026",
        "ee_bdd2": "bdd2_rhd_bridge_2026",
        "sde_bdd2": "sde_bdd2_rhd_bridge_2026",
        "ee_bdd3": "bdd3_rhd_bridge_2026",
        "sde_bdd3": "sde_bdd3_rhd_bridge_2026",
    }

    # Migrate any legacy bdd_ee_1..3 / bdd_sde_1..3 usernames in-place to canonical ee_bdd1..3 / sde_bdd1..3
    legacy_bdd_renames = {
        "bdd_ee_1": "ee_bdd1",
        "bdd_sde_1": "sde_bdd1",
        "bdd_ee_2": "ee_bdd2",
        "bdd_sde_2": "sde_bdd2",
        "bdd_ee_3": "ee_bdd3",
        "bdd_sde_3": "sde_bdd3",
    }
    for old_uname, new_uname in legacy_bdd_renames.items():
        old_user = db.query(User).filter(User.username == old_uname).first()
        if old_user:
            new_exists = db.query(User).filter(User.username == new_uname).first()
            if not new_exists:
                old_user.username = new_uname
                db.flush()
            else:
                db.delete(old_user)
                db.flush()

    for u in data.get("users", []):
        uname = u.get("username")
        assigned_div = design_user_map.get(uname)
        div_id = None
        circle_id = None
        zone_id = None

        if assigned_div:
            div_id = assigned_div.id
            circle_id = assigned_div.circle_id
            zone_id = assigned_div.circle.zone_id if assigned_div.circle else None
        elif uname in ["field_sae", "field_sde", "field_ee"]:
            div_id = dhaka_div.id if dhaka_div else None
            circle_id = dhaka_circle.id if dhaka_circle else None
            zone_id = dhaka_zone.id if dhaka_zone else None
        elif uname == "field_se":
            circle_id = dhaka_circle.id if dhaka_circle else None
            zone_id = dhaka_zone.id if dhaka_zone else None
        elif uname == "field_ace":
            zone_id = dhaka_zone.id if dhaka_zone else None
        elif uname == "bdc_se":
            circle_id = bdc_circle.id if bdc_circle else None
            zone_id = bdc_circle.zone_id if (bdc_circle and bdc_circle.zone) else None

        target_pw_hash = (
            get_password_hash(unified_bdd_passwords[uname])
            if uname in unified_bdd_passwords
            else default_password_hash
        )

        existing_user = db.query(User).filter(User.username == uname).first()
        if not existing_user:
            # Singleton Supreme verification
            if u["role"] == settings.ROLE_SUPREME:
                existing_supreme = db.query(User).filter(User.role == settings.ROLE_SUPREME).first()
                if existing_supreme:
                    logger.warning("Supreme role already held by %s. Skipping duplicate Supreme.", existing_supreme.username)
                    continue

            user_obj = User(
                username=uname,
                email=u.get("email") or f"{uname}@rhd.gov.bd",
                hashed_password=target_pw_hash,
                full_name=u["full_name"],
                role=u["role"],
                designation=u.get("designation"),
                office_division_id=div_id,
                office_circle_id=circle_id,
                office_zone_id=zone_id,
                is_active=True
            )
            db.add(user_obj)
            db.flush()
            user_map[u["role"]] = user_obj
        else:
            existing_user.office_division_id = div_id
            existing_user.office_circle_id = circle_id
            existing_user.office_zone_id = zone_id
            existing_user.full_name = u["full_name"]
            existing_user.designation = u.get("designation")
            existing_user.role = u["role"]
            existing_user.is_active = True
            if uname in unified_bdd_passwords:
                existing_user.hashed_password = target_pw_hash
            user_map[u["role"]] = existing_user

    # 4b. Seed Division-Level Accounts (EE + at least 2 SDEs: sde1_<division> and sde2_<division> for every field division)
    all_divisions = db.query(RhdDivision).order_by(RhdDivision.id).all()
    created_ee_accounts = 0
    created_sde_accounts = 0
    
    used_ee_usernames = set([u.username for u in db.query(User.username).filter(User.username.like("ee_%")).all()])
    used_sde_usernames = set([
        u.username for u in db.query(User.username).filter(
            (User.username.like("sde_%")) | (User.username.like("sde1_%")) | (User.username.like("sde2_%"))
        ).all()
    ])
    used_ee_usernames.update(["ee_bdd1", "ee_bdd2", "ee_bdd3"])
    used_sde_usernames.update(["sde_bdd1", "sde_bdd2", "sde_bdd3"])

    for div in all_divisions:
        circle = div.circle
        zone_id = circle.zone_id if circle else None
        circle_id = div.circle_id
        
        # Check if it's one of the 3 Bridge Design Divisions (already seeded as ee_bdd1..3 / sde_bdd1..3)
        if "Bridge Design Division-1" in div.name or div.code in ["BDD_1", "DIV_065", "DIV_072"]:
            continue
        elif "Bridge Design Division-2" in div.name or div.code in ["BDD_2", "DIV_066", "DIV_073"]:
            continue
        elif "Bridge Design Division-3" in div.name or div.code in ["BDD_3", "DIV_067", "DIV_074"]:
            continue

        clean_name = re.sub(r'[^a-zA-Z0-9]+', '_', div.name.lower()).strip('_')
        clean_circle = re.sub(r'[^a-zA-Z0-9]+', '_', circle.name.lower()).strip('_') if circle else ""
        
        # --- 1. Division Executive Engineer (EE) Account ---
        existing_ee = db.query(User).filter(
            User.office_division_id == div.id, 
            User.role.in_([settings.ROLE_FIELD_EE, settings.ROLE_BDD_EE])
        ).first()

        if not existing_ee:
            ee_username = f"ee_{clean_name}"
            if ee_username in used_ee_usernames:
                ee_username = f"ee_{clean_name}_{clean_circle}"
            if ee_username in used_ee_usernames:
                ee_username = f"ee_{clean_name}_{div.code.lower()}"
                
            email_ee = f"{ee_username}@rhd.gov.bd"
            ee_user = User(
                username=ee_username,
                email=email_ee,
                hashed_password=default_password_hash,
                full_name=f"Executive Engineer, {div.name} Division",
                role=settings.ROLE_FIELD_EE,
                designation=f"Executive Engineer, {div.name} Division",
                office_division_id=div.id,
                office_circle_id=circle_id,
                office_zone_id=zone_id,
                is_active=True
            )
            db.add(ee_user)
            used_ee_usernames.add(ee_username)
            created_ee_accounts += 1
        else:
            used_ee_usernames.add(existing_ee.username)

        # --- 2. Two Sub-Divisional Engineer (SDE) Accounts per Field Division: sde1_<name> & sde2_<name> ---
        sde1_target = f"sde1_{clean_name}"
        sde2_target = f"sde2_{clean_name}"

        # Migrate legacy single sde_<clean_name> (or sde_<clean_name>_<circle>) -> sde1_<clean_name>
        legacy_sde_candidates = db.query(User).filter(
            User.office_division_id == div.id,
            User.role == settings.ROLE_FIELD_SDE,
            User.username.in_([f"sde_{clean_name}", f"sde_{clean_name}_{clean_circle}"])
        ).all()
        for legacy_sde in legacy_sde_candidates:
            if not db.query(User).filter(User.username == sde1_target).first():
                used_sde_usernames.discard(legacy_sde.username)
                legacy_sde.username = sde1_target
                legacy_sde.email = f"{sde1_target}@rhd.gov.bd"
                legacy_sde.full_name = f"Sub-Divisional Engineer-1, {div.name} Division"
                legacy_sde.designation = f"Sub-Divisional Engineer, {div.name} Sub-Division-1"
                used_sde_usernames.add(sde1_target)
                db.flush()
            else:
                used_sde_usernames.discard(legacy_sde.username)
                db.delete(legacy_sde)
                db.flush()

        for slot_idx, base_sde_uname in ((1, sde1_target), (2, sde2_target)):
            existing_slot = db.query(User).filter(User.username == base_sde_uname).first()
            if not existing_slot:
                sde_username = base_sde_uname
                if sde_username in used_sde_usernames:
                    sde_username = f"sde{slot_idx}_{clean_name}_{clean_circle}"
                if sde_username in used_sde_usernames:
                    sde_username = f"sde{slot_idx}_{clean_name}_{div.code.lower()}"

                sde_user = User(
                    username=sde_username,
                    email=f"{sde_username}@rhd.gov.bd",
                    hashed_password=default_password_hash,
                    full_name=f"Sub-Divisional Engineer-{slot_idx}, {div.name} Division",
                    role=settings.ROLE_FIELD_SDE,
                    designation=f"Sub-Divisional Engineer, {div.name} Sub-Division-{slot_idx}",
                    office_division_id=div.id,
                    office_circle_id=circle_id,
                    office_zone_id=zone_id,
                    is_active=True
                )
                db.add(sde_user)
                used_sde_usernames.add(sde_username)
                created_sde_accounts += 1
            else:
                existing_slot.office_division_id = div.id
                existing_slot.office_circle_id = circle_id
                existing_slot.office_zone_id = zone_id
                existing_slot.is_active = True
                used_sde_usernames.add(existing_slot.username)

    db.flush()
    if created_ee_accounts > 0 or created_sde_accounts > 0:
        logger.info("Seeded %d EE accounts and %d SDE accounts across all RHD divisions.", created_ee_accounts, created_sde_accounts)

    # 5. Pre-seed Sample Bridge and Culvert Submissions across Workflow States
    sample_bridge = db.query(BridgeAcquisition).filter(BridgeAcquisition.code == "MIS-BRG-2026-00001").first()
    road_n1 = db.query(Road).filter(Road.road_number == "N1").first()
    creator = user_map.get("FIELD_SAE") or db.query(User).first()

    if not sample_bridge:
        sample_bridge = BridgeAcquisition(
            code="MIS-BRG-2026-00001",
            workflow_status="FORWARDED_TO_BDC_SE",
            current_holder_role="BDC_SE",
            created_by_id=creator.id if creator else None,
            zone_id=dhaka_zone.id if dhaka_zone else None,
            circle_id=dhaka_circle.id if dhaka_circle else None,
            division_id=dhaka_div.id if dhaka_div else None,
            proposed_bridge_type="PC Girder Bridge",
            road_type_id=1,
            road_id=road_n1.id if road_n1 else 1,
            road_name="Dhaka (Jatrabari)-Comilla (Mainamati)-Chittagong-Teknaf Road",
            road_link_name_no="N1-Link-04",
            chainage_km=194.0,
            chainage_m=210.0,
            location_chainage_gps_text="Ch 194+210 to Ch 194+275 (Kagazpur Bridge)",
            location_google_map_link="https://webmap.rhdbridge.com/?lat=23.4567&lng=90.8765&code=MIS-BRG-2026-00001",
            location_lat_lng="23.456700, 90.876500",
            bridge_name="Kagazpur Major Bridge",
            river_channel_name="Meghna Branch Canal",
            channel_width_m=65.0,
            nav_clearance_authority="BIWTA",
            nav_clearance_class="Class-II",
            nav_vertical_clearance_m=12.20,
            nav_horizontal_clearance_m=76.22,
            reference_datum_type="MSL",
            reference_benchmark_location="BM on East Abutment of Existing Bridge (Ch 194+200)",
            reference_benchmark_lat_lng="23.456650, 90.876480",
            existing_mid_span_girder_bottom_rl=8.45,
            existing_bridge_length="45.0m",
            existing_span_arrangement="15m + 15m + 15m",
            existing_foundation_type="Pile",
            has_existing_foundation_utility_layout="Yes",
            highest_flood_level_hfl=7.80,
            standard_high_water_level_shwl=6.90,
            lowest_water_level_lwl=2.10,
            highest_tide_level_htl=6.50,
            lowest_tide_level_ltl=2.30,
            survey_time_water_level=4.20,
            survey_date="15/10/2026",
            river_tidal_type="Tidal",
            tidal_dry_season_htl=4.50,
            tidal_dry_season_ltl=1.80,
            tidal_rainy_season_htl=6.50,
            tidal_rainy_season_ltl=2.30,
            stream_flow_direction="North to South (Downstream to Meghna)",
            zero_chainage_reference_point="Zero BM at Jatrabari Intersection",
            zero_chainage_lat_lng="23.710400, 90.435200",
            cross_road_at_approach="Yes, Shown In Drawing",
            proposed_alignment="New Alignment",
            proposed_existing_alignment_offset="Upstream",
            electrification_work_required="Yes",
            proposed_bridge_length_m=65.0,
            proposed_span_arrangement_m="20m + 25m + 20m",
            proposed_mid_span_bottom_rl=10.20,
            pier_protective_work_required="Required (Fender piles & stone pitching)",
            proposed_max_height_approach_road="3.5m",
            ancillary_work_required="Bank revetment 50m U/S & D/S, Solar lighting",
            remarks="Heavy commercial corridor. Requires high-strength concrete girder design.",
            bms_chainage="Ch 194+210",
            bms_google_map_link="https://webmap.rhdbridge.com/?lat=23.4567&lng=90.8765",
            bms_lat_lng="23.456700, 90.876500",
            total_borehole_count=4
        )
        db.add(sample_bridge)
        db.flush()

        log1 = WorkflowAuditLog(
            acquisition_type="BRIDGE",
            acquisition_id=sample_bridge.id,
            actor_name="Md. Tareq Hasan",
            actor_role="FIELD_SAE",
            actor_office="Sub-Assistant Engineer, Dhaka Road Division",
            from_status="DRAFT_FIELD",
            to_status="PENDING_FIELD_EE_AUTH",
            action="FORWARD_TO_EE",
            endorsement_note="Initial survey completed with river soundings and chainage benchmarking."
        )
        log2 = WorkflowAuditLog(
            acquisition_type="BRIDGE",
            acquisition_id=sample_bridge.id,
            actor_name="Engr. Shamim Ahmed",
            actor_role="FIELD_EE",
            actor_office="Executive Engineer, Dhaka Road Division",
            from_status="PENDING_FIELD_EE_AUTH",
            to_status="FORWARDED_TO_FIELD_SE",
            action="EE_AUTHORIZATION",
            endorsement_note="Verified on site. Soil report and EE demand letter attached."
        )
        log3 = WorkflowAuditLog(
            acquisition_type="BRIDGE",
            acquisition_id=sample_bridge.id,
            actor_name="Engr. Mahbubur Rahman",
            actor_role="FIELD_SE",
            actor_office="Superintending Engineer, Dhaka Road Circle",
            from_status="FORWARDED_TO_FIELD_SE",
            to_status="FORWARDED_TO_FIELD_ACE",
            action="SE_ENDORSEMENT",
            endorsement_note="Recommended for immediate design acquisition."
        )
        log4 = WorkflowAuditLog(
            acquisition_type="BRIDGE",
            acquisition_id=sample_bridge.id,
            actor_name="Engr. AKM Fazlul Haque",
            actor_role="FIELD_ACE",
            actor_office="Additional Chief Engineer, Dhaka Zone",
            from_status="FORWARDED_TO_FIELD_ACE",
            to_status="FORWARDED_TO_BMW_ACE",
            action="ZONE_ACE_ENDORSEMENT",
            endorsement_note="Endorsed and forwarded to Bridge Management Wing."
        )
        db.add_all([log1, log2, log3, log4])
    else:
        # Guarantee zone, circle, division are strictly oriented
        sample_bridge.zone_id = dhaka_zone.id if dhaka_zone else None
        sample_bridge.circle_id = dhaka_circle.id if dhaka_circle else None
        sample_bridge.division_id = dhaka_div.id if dhaka_div else None
        if not sample_bridge.chainage_km:
            sample_bridge.chainage_km = 194.0
            sample_bridge.chainage_m = 210.0

    # Sample Bridge 2: Gazipur Division (for demonstrating multi-division jurisdiction & NAS folders)
    gazipur_div = db.query(RhdDivision).filter(RhdDivision.name == "Gazipur").first()
    if gazipur_div:
        sample_bridge_2 = db.query(BridgeAcquisition).filter(BridgeAcquisition.code == "MIS-BRG-2026-00002").first()
        road_n3 = db.query(Road).filter(Road.road_number == "N3").first()
        if not sample_bridge_2:
            sample_bridge_2 = BridgeAcquisition(
                code="MIS-BRG-2026-00002",
                workflow_status="DRAFT_FIELD",
                current_holder_role="FIELD_SAE",
                created_by_id=creator.id if creator else None,
                zone_id=gazipur_div.circle.zone_id if (gazipur_div.circle and gazipur_div.circle.zone) else None,
                circle_id=gazipur_div.circle_id,
                division_id=gazipur_div.id,
                proposed_bridge_type="Pre-stressed Concrete Girder Bridge",
                road_type_id=1,
                road_id=road_n3.id if road_n3 else None,
                road_name="Dhaka-Mymensingh Road",
                chainage_km=34.0,
                chainage_m=800.0,
                location_chainage_gps_text="Ch 34+800 (Turag Relief Bridge)",
                location_google_map_link="https://webmap.rhdbridge.com/?lat=23.9920&lng=90.4125&code=MIS-BRG-2026-00002",
                location_lat_lng="23.992000, 90.412500",
                bridge_name="Turag Relief Bridge",
                river_channel_name="Turag Overflow Canal",
                channel_width_m=48.0,
                nav_clearance_authority="BIWTA",
                nav_clearance_class="Class-III",
                nav_vertical_clearance_m=7.62,
                nav_horizontal_clearance_m=30.48,
                reference_datum_type="MSL",
                reference_benchmark_location="TBM on Gazipur Sub-station wall",
                reference_benchmark_lat_lng="23.991800, 90.412200",
                highest_flood_level_hfl=8.20,
                lowest_water_level_lwl=2.40,
                standard_high_water_level_shwl=7.50,
                proposed_bridge_length_m=50.0,
                proposed_span_arrangement_m="25m + 25m",
                proposed_mid_span_bottom_rl=10.50,
                total_borehole_count=3,
                remarks="High traffic bypass link between Gazipur industrial zone and Joydebpur."
            )
            db.add(sample_bridge_2)
        else:
            sample_bridge_2.zone_id = gazipur_div.circle.zone_id if (gazipur_div.circle and gazipur_div.circle.zone) else None
            sample_bridge_2.circle_id = gazipur_div.circle_id
            sample_bridge_2.division_id = gazipur_div.id

    # Sample Culvert: Dhaka Road Division
    sample_culvert = db.query(CulvertAcquisition).filter(CulvertAcquisition.code == "MIS-CLV-2026-00001").first()
    road_r110 = db.query(Road).filter(Road.road_number == "R110").first()

    if not sample_culvert:
        sample_culvert = CulvertAcquisition(
            code="MIS-CLV-2026-00001",
            workflow_status="PENDING_FIELD_EE_AUTH",
            current_holder_role="FIELD_EE",
            created_by_id=creator.id if creator else None,
            zone_id=dhaka_zone.id if dhaka_zone else None,
            circle_id=dhaka_circle.id if dhaka_circle else None,
            division_id=dhaka_div.id if dhaka_div else None,
            road_type_id=2,
            road_id=road_r110.id if road_r110 else 2,
            road_name="Dhaka-Demra Road",
            culvert_name="Demra Irrigation Culvert",
            chainage_km=12.0,
            chainage_m=450.0,
            location_chainage_lrp_gps="Ch 12+450 (GPS: 23.7250, 90.4910)",
            location_google_map_link="https://webmap.rhdbridge.com/?lat=23.7250&lng=90.4910&code=MIS-CLV-2026-00001",
            location_lat_lng="23.725000, 90.491000",
            is_flash_flood_prone="No",
            is_haor_area="No",
            is_tidal_area="Yes",
            reference_datum_type="MSL",
            reference_benchmark_location="TBM on concrete guide post at Ch 12+400",
            reference_benchmark_lat_lng="23.724900, 90.490900",
            cross_road_at_approach="Yes, Shown In Drawing",
            nav_clearance_required="No",
            highest_flood_level_hfl=5.80,
            lowest_water_level_lwl=1.20,
            standard_high_water_level_shwl=5.10,
            highest_tide_level_htl=4.90,
            lowest_tide_level_ltl=1.50,
            existing_culvert_type="Rectangular Culvert",
            no_of_vent=2,
            length_of_each_vent_m=3.5,
            total_length_m=7.0,
            height_m=2.5,
            width_m=7.5,
            top_slab_thickness_mm=300.0,
            side_wall_thickness_mm=350.0,
            bottom_slab_thickness_mm=350.0,
            existing_structure_condition="Severely distressed top slab, exposed rebars",
            foundation_condition="Scouring observed at downstream apron",
            existing_remarks="Culvert capacity insufficient during heavy monsoon discharge.",
            proposed_alignment="For Existing Culvert",
            proposed_existing_alignment_offset="At the same alignment",
            proposed_culvert_category="New Culvert",
            proposed_new_sub_type="Rectangular Box Culvert",
            proposed_no_of_vent=3,
            proposed_length_each_vent_m=4.5,
            proposed_total_length_m=13.5,
            proposed_clear_height_m=3.0,
            proposed_clear_width_m=13.5,
            proposed_remarks="Construct 3-vent RCC box culvert with RCC drop walls and CC block protection.",
            total_borehole_count=2
        )
        db.add(sample_culvert)
        db.flush()

        log_clv = WorkflowAuditLog(
            acquisition_type="CULVERT",
            acquisition_id=sample_culvert.id,
            actor_name="Md. Tareq Hasan",
            actor_role="FIELD_SAE",
            actor_office="Sub-Assistant Engineer, Dhaka Road Division",
            from_status="DRAFT_FIELD",
            to_status="PENDING_FIELD_EE_AUTH",
            action="FORWARD_TO_EE",
            endorsement_note="Demra culvert acquisition form completed. Awaiting EE authorization."
        )
        db.add(log_clv)
    else:
        sample_culvert.zone_id = dhaka_zone.id if dhaka_zone else None
        sample_culvert.circle_id = dhaka_circle.id if dhaka_circle else None
        sample_culvert.division_id = dhaka_div.id if dhaka_div else None
        if not sample_culvert.chainage_km:
            sample_culvert.chainage_km = 12.0
            sample_culvert.chainage_m = 450.0

    # 5b. Common Example Bridge & Culvert for EVERY Field Division (in each division's own name)
    created_div_bridge_examples = 0
    created_div_culvert_examples = 0
    for div in all_divisions:
        # Skip central Bridge Design Divisions (they review designs rather than originate field surveys)
        if (
            "Bridge Design Division" in div.name
            or div.code in ["BDD_1", "BDD_2", "BDD_3", "DIV_065", "DIV_066", "DIV_067", "DIV_072", "DIV_073", "DIV_074"]
        ):
            continue

        div_circle = div.circle
        div_zone_id = div_circle.zone_id if div_circle else None
        div_circle_id = div.circle_id
        div_road = db.query(Road).filter(Road.division_id == div.id).first() or road_n1
        div_creator = (
            db.query(User)
            .filter(User.office_division_id == div.id, User.is_active == True)
            .first()
            or creator
        )

        # Common Example Bridge for this division
        ex_brg_code = f"EX-BRG-{div.code}"
        ex_brg = db.query(BridgeAcquisition).filter(BridgeAcquisition.code == ex_brg_code).first()
        if not ex_brg:
            ex_brg = BridgeAcquisition(
                code=ex_brg_code,
                workflow_status="DRAFT_FIELD",
                current_holder_role="FIELD_SAE",
                created_by_id=div_creator.id if div_creator else None,
                zone_id=div_zone_id,
                circle_id=div_circle_id,
                division_id=div.id,
                proposed_bridge_type="PC Girder Bridge",
                road_type_id=div_road.road_type_id if div_road else 1,
                road_id=div_road.id if div_road else None,
                road_name=div_road.road_name if div_road else f"{div.name} Primary Corridor Road",
                chainage_km=12.0,
                chainage_m=250.0,
                location_chainage_gps_text=f"Ch 12+250 ({div.name} Example Bridge)",
                location_google_map_link=f"https://webmap.rhdbridge.com/?lat=23.6850&lng=90.3563&code={ex_brg_code}",
                location_lat_lng="23.685000, 90.356300",
                bridge_name=f"{div.name} Division Example Bridge",
                river_channel_name=f"{div.name} Reference Channel",
                channel_width_m=65.0,
                nav_clearance_authority="BIWTA",
                nav_clearance_class="Class-II",
                nav_vertical_clearance_m=12.20,
                nav_horizontal_clearance_m=76.22,
                reference_datum_type="MSL",
                reference_benchmark_location=f"Reference BM on East Abutment ({div.name} Division Example)",
                reference_benchmark_lat_lng="23.684950, 90.356280",
                existing_mid_span_girder_bottom_rl=8.45,
                existing_bridge_length="45.0m",
                existing_span_arrangement="15m + 15m + 15m",
                existing_foundation_type="Pile",
                has_existing_foundation_utility_layout="No",
                highest_flood_level_hfl=7.80,
                standard_high_water_level_shwl=6.90,
                lowest_water_level_lwl=2.10,
                survey_time_water_level=4.20,
                survey_date="15/10/2026",
                river_tidal_type="Not Tidal",
                stream_flow_direction="North to South",
                proposed_alignment="New Alignment",
                proposed_existing_alignment_offset="Upstream",
                electrification_work_required="Yes",
                proposed_bridge_length_m=65.0,
                proposed_span_arrangement_m="20m + 25m + 20m",
                proposed_mid_span_bottom_rl=10.20,
                pier_protective_work_required="Required (Fender piles & stone pitching)",
                proposed_max_height_approach_road="3.5m",
                ancillary_work_required="Bank revetment 50m U/S & D/S",
                remarks=f"Standard reference example dossier for {div.name} Division.",
                total_borehole_count=2
            )
            db.add(ex_brg)
            created_div_bridge_examples += 1
        else:
            ex_brg.zone_id = div_zone_id
            ex_brg.circle_id = div_circle_id
            ex_brg.division_id = div.id

        # Common Example Culvert for this division
        ex_clv_code = f"EX-CLV-{div.code}"
        ex_clv = db.query(CulvertAcquisition).filter(CulvertAcquisition.code == ex_clv_code).first()
        if not ex_clv:
            ex_clv = CulvertAcquisition(
                code=ex_clv_code,
                workflow_status="DRAFT_FIELD",
                current_holder_role="FIELD_SAE",
                created_by_id=div_creator.id if div_creator else None,
                zone_id=div_zone_id,
                circle_id=div_circle_id,
                division_id=div.id,
                road_type_id=div_road.road_type_id if div_road else 2,
                road_id=div_road.id if div_road else None,
                road_name=div_road.road_name if div_road else f"{div.name} Primary Corridor Road",
                culvert_name=f"{div.name} Division Example Culvert",
                chainage_km=8.0,
                chainage_m=450.0,
                location_chainage_lrp_gps="Ch 8+450",
                location_google_map_link=f"https://webmap.rhdbridge.com/?lat=23.7250&lng=90.4910&code={ex_clv_code}",
                location_lat_lng="23.725000, 90.491000",
                is_flash_flood_prone="No",
                is_haor_area="No",
                is_tidal_area="No",
                reference_datum_type="MSL",
                reference_benchmark_location=f"TBM on concrete guide post ({div.name} Division Example)",
                reference_benchmark_lat_lng="23.724900, 90.490900",
                cross_road_at_approach="No",
                nav_clearance_required="No",
                highest_flood_level_hfl=5.80,
                lowest_water_level_lwl=1.20,
                standard_high_water_level_shwl=5.10,
                existing_culvert_type="Rectangular Culvert",
                no_of_vent=2,
                length_of_each_vent_m=3.5,
                total_length_m=7.0,
                height_m=2.5,
                width_m=7.5,
                top_slab_thickness_mm=300.0,
                side_wall_thickness_mm=350.0,
                bottom_slab_thickness_mm=350.0,
                existing_structure_condition="Reference sample condition assessment",
                foundation_condition="Reference sample foundation assessment",
                existing_remarks=f"Standard reference culvert example for {div.name} Division.",
                proposed_alignment="For Existing Culvert",
                proposed_existing_alignment_offset="At the same alignment",
                proposed_culvert_category="New Culvert",
                proposed_new_sub_type="Rectangular Box Culvert",
                proposed_no_of_vent=3,
                proposed_length_each_vent_m=4.5,
                proposed_total_length_m=13.5,
                proposed_clear_height_m=3.0,
                proposed_clear_width_m=13.5,
                proposed_remarks=f"Standard reference 3-vent RCC box culvert example for {div.name} Division.",
                total_borehole_count=1
            )
            db.add(ex_clv)
            created_div_culvert_examples += 1
        else:
            ex_clv.zone_id = div_zone_id
            ex_clv.circle_id = div_circle_id
            ex_clv.division_id = div.id

    if created_div_bridge_examples or created_div_culvert_examples:
        logger.info(
            "Seeded %d per-division example bridges and %d per-division example culverts.",
            created_div_bridge_examples,
            created_div_culvert_examples,
        )

    # 5c. Enforce statutory Bridge Design Division vesting across all bridge & culvert records
    # Ensures Dhaka/Mymensingh/Rangpur -> BDD-1, Sylhet/Comilla/Chattogram -> BDD-2, Khulna/Barishal/Rajshahi/Gopalganj -> BDD-3
    reconciled_vesting = 0
    for model_cls in (BridgeAcquisition, CulvertAcquisition):
        for rec in db.query(model_cls).all():
            vested = get_vested_design_division(
                db,
                zone_id=rec.zone_id,
                circle_id=rec.circle_id,
                division_id=rec.division_id,
            )
            if vested and rec.assigned_bdd_division_id != vested.id:
                rec.assigned_bdd_division_id = vested.id
                reconciled_vesting += 1
    if reconciled_vesting:
        logger.info("Reconciled statutory Bridge Design Division vesting on %d demand records.", reconciled_vesting)

    db.commit()

    # Synchronize all demand placements to the NAS folder hierarchy
    try:
        from backend.services.nas_storage import nas_storage
        nas_storage.sync_all_database_records(db)
        logger.info("NAS Staged hierarchy successfully populated with demand JSON manifests.")
    except Exception as e:
        logger.debug("NAS sync notice in seed: %s", e)

    db.close()
    logger.info("Database seeding completed successfully.")

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    seed_database()
