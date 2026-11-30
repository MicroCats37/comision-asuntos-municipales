"""Core admin UI customizations."""

from types import MethodType

from django.contrib import admin

# ---------------------------------------------------------------------------------------------
# SECTION DEFINITIONS — order defines sidebar order
# Each entry: (section_name, [model_object_names in display order])
# ---------------------------------------------------------------------------------------------
_LIQUIDACIONES_SECTION_ORDER = [
    ("Liquidación", ["LiquidacionGeneral", "LiquidacionDelegado"]),
    (
        "Liquidaciones por Tipo",
        [
            "LiquidacionEdificacionProxy",
            "LiquidacionHabilitacionUrbanaProxy",
            "LiquidacionMecanicaSuelosProxy",
            "LiquidacionTaludesProxy",
            "LiquidacionInspeccionObraProxy",
            "LiquidacionImpactoVialProxy",
        ],
    ),
    (
        "Tarifas y Reglas",
        [
            "TarifaLiquidacionBase",
            "TarifaPorMetroCuadrado",
            "TarifaPorCategoriaVisitas",
            "TarifaPorcentajeObra",
            "DerechoPorcentajeObra",
            "DerechoPorMetroCuadrado",
            "LiquidacionEspecialidadDisponibles",
        ],
    ),
    (
        "Profesionales",
        [
            "Delegado",
            "DelegadoOperacion",
            "Inspector",
            "InspectorOperacion",
            "Proyectista",
        ],
    ),
    ("Catálogos", ["TipoLiquidacion", "LiquidacionCodigo"]),
    ("Proyectos", ["Proyecto"]),
]

# Fast lookup: model_name -> section name
_MODEL_TO_SECTION = {model_name: section for section, names in _LIQUIDACIONES_SECTION_ORDER for model_name in names}

# ---------------------------------------------------------------------------------------------
# FINANZAS — the app does NOT publish its own sidebar modules.
#
# The RH/Finanzas groups (RH Inspector, RH Delegado, Repartición Estacional,
# Impuestos y Tasas, Descuentos Inspector) are hidden from the admin index.
# The models, their migrations, their data and their API endpoints are
# untouched: they only stop being listed in the sidebar. The models that the
# CAM taxonomy manages as "vigencia" (IGV, UIT, TasaDelegado,
# EscalaDescuentoInspector) stay reachable through the cross-app "Vigencias"
# section built below.
# ---------------------------------------------------------------------------------------------

_VIGENCIA_MODEL_ORDER = [
    "TarifaBasePorcentajeObraProxy",
    "TarifaBaseMetroCuadradoProxy",
    "TarifaBaseVisitasProxy",
    "DerechoPorcentajeObra",
    "DerechoPorMetroCuadrado",
    "IGV",
    "UIT",
    "EscalaDescuentoInspector",
    "TasaDelegado",
    "LiquidacionEspecialidadDisponibles",
]
_VIGENCIA_MODEL_NAMES = {
    *_VIGENCIA_MODEL_ORDER,
    "TarifaLiquidacionBase",
}

_HIDDEN_APP_LABELS = {"django_q", "token_blacklist"}

# ---------------------------------------------------------------------------------------------
# ENTIDADES — only the two models the back office actually operates on are
# listed in the sidebar. The rest (Bancos, Contactos, Departamentos,
# Provincias, Distritos) keep their code, their data and their direct URL; they
# are simply not offered in the navigation.
# ---------------------------------------------------------------------------------------------
_ENTIDADES_APP_LABEL = "entidades"
_ENTIDADES_VISIBLE_MODELS = ("Municipalidad", "Entidad")


def _filtrar_entidades_visibles(app_list):
    """Restrict the ENTIDADES entry of the app list to the visible models."""
    for app in app_list:
        if app["app_label"] != _ENTIDADES_APP_LABEL:
            continue
        app["models"] = [
            model
            for model in app["models"]
            if model["object_name"] in _ENTIDADES_VISIBLE_MODELS
        ]
    return app_list


def _build_liquidacion_sections(liquidaciones_app):
    """Build pseudo-app entries for liquidaciones models, grouped by section."""
    all_models = liquidaciones_app["models"]

    # Index all models by object_name for O(1) lookup
    by_name = {m["object_name"]: m for m in all_models}

    # Collect models per section, preserving section order and model order within
    section_models = {section: [] for section, _ in _LIQUIDACIONES_SECTION_ORDER}
    for section, model_names in _LIQUIDACIONES_SECTION_ORDER:
        for name in model_names:
            if name in by_name:
                section_models[section].append(by_name[name])

    # Build pseudo-app entries
    pseudo_apps = []
    for (section_name, _), models in zip(_LIQUIDACIONES_SECTION_ORDER, section_models.values()):
        if not models:
            continue
        first_model = models[0]
        pseudo_apps.append(
            {
                "app_label": section_name.lower().replace(" ", "_"),
                "app_name": section_name,
                "app_url": first_model["admin_url"],
                "has_module_perms": True,
                "has_visible_models": True,
                "models": models,
                "name": section_name,
            }
        )

    return pseudo_apps


def _build_vigencias_section(liquidaciones_app, finanzas_app):
    """Build one sidebar section for every model managed by a validity period."""
    by_name = {
        model["object_name"]: model
        for app in (liquidaciones_app, finanzas_app)
        if app
        for model in app["models"]
    }
    models = [by_name[name] for name in _VIGENCIA_MODEL_ORDER if name in by_name]
    if not models:
        return None

    return {
        "app_label": "vigencias",
        "app_name": "Vigencias",
        "app_url": models[0]["admin_url"],
        "has_module_perms": True,
        "has_visible_models": True,
        "models": models,
        "name": "Vigencias",
    }


def _sin_modelos_vigencia(app):
    """Keep validity models out of their former module-specific sidebar groups."""
    return {
        **app,
        "models": [
            model
            for model in app["models"]
            if model["object_name"] not in _VIGENCIA_MODEL_NAMES
        ],
    }


def _regroup_app_list(original_get_app_list):
    """
    Return a get_app_list wrapper that groups liquidaciones models into
    pseudo-app sections, keeps the cross-app "Vigencias" section and trims the
    ENTIDADES navigation down to the models the back office operates on.

    The finanzas app does not publish sidebar modules of its own: its RH
    groups (RH Inspector, RH Delegado, Repartición Estacional, Impuestos y
    Tasas, Descuentos Inspector) are hidden. Nothing is unregistered — the
    models keep working behind their direct URL.
    """

    def get_app_list(self, request, app_label=None):
        app_list = _filtrar_entidades_visibles(original_get_app_list(request, app_label))

        liquidaciones_app = None
        finanzas_app = None
        for app in app_list:
            if app["app_label"] == "liquidaciones":
                liquidaciones_app = app
            elif app["app_label"] == "finanzas":
                finanzas_app = app

        if not liquidaciones_app and not finanzas_app:
            return app_list

        result = [
            app
            for app in app_list
            if app["app_label"] not in {
                "liquidaciones",
                "finanzas",
                *_HIDDEN_APP_LABELS,
            }
        ]

        vigencias_section = _build_vigencias_section(liquidaciones_app, finanzas_app)
        if vigencias_section:
            result.insert(0, vigencias_section)

        if liquidaciones_app:
            result.extend(_build_liquidacion_sections(_sin_modelos_vigencia(liquidaciones_app)))

        return result

    return get_app_list


if not getattr(admin.site, "_cam_liquidacion_promoted", False):
    admin.site.get_app_list = MethodType(
        _regroup_app_list(admin.site.get_app_list),
        admin.site,
    )
    admin.site._cam_liquidacion_promoted = True
