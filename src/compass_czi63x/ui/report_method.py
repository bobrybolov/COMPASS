"""S12 source catalogue and proposed bindings, never a generated report."""
from dataclasses import dataclass
from hashlib import sha256
import json
import re

from compass_czi63x.contracts import canonical
from compass_czi63x_ui.source_profile import bounded_source_file
from .foundation_client import ClientError
from .measurement_method import MeasurementMethod
from .screen_catalogue import screen_catalogue


@dataclass(frozen=True)
class ReportViewRequirement:
    view_id: str
    title: str
    group_id: str
    group_title: str
    unit: str | None
    source_binding_status: str
    proposed_binding: str
    limitation: str


@dataclass(frozen=True)
class ReportMethod:
    sources: tuple
    groups: tuple[tuple[str, str], ...]
    views: tuple[ReportViewRequirement, ...]
    rules: str
    documents: tuple[str, ...]

    @classmethod
    def from_profile(cls, profile):
        try:
            measurement = MeasurementMethod.from_profile(profile)
            report = json.loads(measurement.documents[1])
            catalogue = screen_catalogue()
            guide = bounded_source_file(profile.root, catalogue["source_path"])
            inventory = bounded_source_file(profile.root, "docs/design/registers/chart_inventory_101.json")
            guide_raw, inventory_raw = guide.read_bytes(), inventory.read_bytes()
            if (sha256(guide_raw).hexdigest() != catalogue["source_sha256"]
                    or sha256(inventory_raw).hexdigest() != catalogue["chart_inventory_sha256"]):
                raise ValueError("report design catalogue changed")
            section = guide_raw.decode("utf-8").split("### 4.1. G01–G70:", 1)[1].split("### 4.2.", 1)[0]
            proposed = {}
            for line in section.splitlines():
                match = re.fullmatch(r"\| (G\d{2}) \| (.*?) \| (.*?) \|", line)
                if match:
                    identity, title, binding = match.groups()
                    if identity in proposed:
                        raise ValueError("duplicate proposed view")
                    proposed[identity] = (title, binding)
            expected = {f"G{i:02}" for i in range(1, 71)}
            if set(proposed) != expected:
                raise ValueError("incomplete G binding proposal")
            view_rows = next(x["views"] for x in catalogue["screens"] if x["screen_id"] == "S12")
            panels = report["panels"]
            memberships = [(view_id, p["id"], p["title_ru"]) for p in panels for view_id in p["chart_ids"]]
            if len(panels) != 15 or len(memberships) != 70 or {x[0] for x in memberships} != expected:
                raise ValueError("report source group membership changed")
            groups = tuple((p["id"], p["title_ru"]) for p in panels)
            by_view = {row[0]: row[1:] for row in memberships}
            special = {
                "G09": "T47 pending: разные size-reference roles/fit scopes. В старой T47/V47 формулировке "
                       "упомянут split; guide4.1 именует SizeCalibrationRows. Это не принятый backend DTO.",
                "G16": "T47 pending: требуются отдельные ΔAP50 и ΔAP75 с matching denominators; AP75 не опускается.",
                "G21": "T47 pending: нужна строка на каждую expected scene, не aggregate counts вместо matrix.",
                "G55": "T47 pending: полный metric qualification ledger; исходный один metric ID недостаточен.",
            }
            views = []
            if len(view_rows) != 70 or {x["view_id"] for x in view_rows} != expected:
                raise ValueError("UI catalogue missing expected G views")
            for view in view_rows:
                identity = view["view_id"]
                title, binding = proposed[identity]
                if view["renderer_implementation"] != "MISSING" or view["observed_results_present"]:
                    raise ValueError("source requirement is not an observed report")
                group_id, group_title = by_view[identity]
                limitation = special.get(identity, "Typed report/view data adapter и renderer отсутствуют; "
                                         "proposed binding не является реализованным DTO.")
                if title != view["title"]:
                    binding = "Guide title: " + title + "\n" + binding
                views.append(ReportViewRequirement(identity, view["title"], group_id, group_title, view["unit"],
                             view["source_binding_status"], binding, limitation))
            rules = "\n\n".join((
                "DOCUMENT_ONLY — реестр 70 требований в 15 группах. Actual report/snapshot/coverage/chart payload: NOT_PROVIDED.",
                "Source route:\n" + canonical(report["route"]),
                "Selected segmentation route definition (document only):\n" + canonical(report["segmentation_routes"]),
                report["data_contract"]["route_display"],
                "Actual selected route/profile/plan/qualification/reference/coverage: NOT_PROVIDED. "
                "Frozen report snapshot must retain these identities; route-method comparison is separate from AB/BC. "
                "All 70 G IDs and 15 groups remain requirements, not observed plots.",
                "Metric/identity contract:\n" + canonical(report["data_contract"]),
                "Visual rules:\n" + "\n".join(report["visual_rules"]),
                "Linked read-only inspector:\n" + canonical(report["volume_inspector"]),
                "Offline overview не обещает доступность live volumes. Plotly/reader/codec/runtime qualification не подтверждены.",
                "Нет научных fake plots, CDN, self-started inference, model loading или metric recalculation. "
                "Report generation/export требуют actual immutable report DTO и capability.",
                "Current primary C и A/B controls различаются; report, product и comparison completion независимы. "
                "Local C в проекте не подменяет общий frozen C для межпроектного сравнения.",
                "31 original G metric_ids пусты; предложенные guide bindings и special G09/G16/G21/G55 "
                "не объявляются scientific/backend acceptance. Нужна scoped T47 реализация.",
                "P11 ZWIN0.2 — provenance; текущий P03v0.7. Состояния report-not-created, partial, stale, "
                "unavailable/error и valid numeric zero требуют actual data; 501 не подтверждает отсутствие report.",
            ))
            return cls(measurement.sources, groups, tuple(views), rules, measurement.documents)
        except ClientError:
            raise
        except (ValueError, TypeError, KeyError, IndexError, StopIteration, OSError) as exc:
            raise ClientError("UI_REPORT_DOCUMENT_UNSUPPORTED",
                              "Report source/catalogue/bindings изменены или не соответствуют закреплённому реестру.") from exc
