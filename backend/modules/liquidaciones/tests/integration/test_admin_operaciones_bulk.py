"""Integration tests for the bulk-operation admin entry (alta masiva).

Covered behaviours:

* authorization + rendering of both bulk pages (Delegado / Inspector);
* blank rows being ignored;
* valid rows going through the existing import Resources (no rule is
  reimplemented by the grid);
* the atomic guarantee: one failing row leaves no partial data behind;
* the XLSX template download (exact importer headers + reference sheet);
* the changelist entry links and the non-blocking date guidance.

``django.test.Client`` is used on purpose — justified exception to the
project test contract: ``django.contrib.admin`` views are not exposed
through the Ninja ``TestClient``.
"""

from io import BytesIO

import pytest
from openpyxl import load_workbook

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse

from modules.entidades.domain.models.municipalidad import Municipalidad
from modules.liquidaciones.admin.forms_operaciones_bulk import (
    DELEGADO_BULK_CONFIG,
    INSPECTOR_BULK_CONFIG,
    DelegadoOperacionBulkFormSet,
    InspectorOperacionBulkFormSet,
)
from modules.liquidaciones.domain.models import (
    DelegadoOperacion,
    DelegadoOperacionPeriodo,
    InspectorOperacion,
    InspectorOperacionPeriodo,
    TipoLiquidacion,
)
from modules.liquidaciones.domain.resources import (
    DelegadoOperacionResource,
    InspectorOperacionResource,
)
from modules.usuarios.domain.models.perfil_ingeniero import (
    EspecialidadRevision,
    PerfilIngeniero,
)

pytestmark = pytest.mark.django_db

XLSX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)


# ── Fixtures ────────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _sin_manifest_de_staticfiles(settings):
    """El admin renderiza {% static %}: sin manifest no hay CSS en tests."""
    settings.STORAGES = {
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
    }


@pytest.fixture
def admin_client(client):
    """Django test client autenticado como superusuario."""
    user_model = get_user_model()
    admin_user = user_model.objects.create_superuser(
        username="admin_bulk",
        password="admin-pass-123",
        email="admin_bulk@example.com",
        dni="87654321",
    )
    client.force_login(admin_user)
    return client


@pytest.fixture
def perfil_cip(db):
    """Perfil ya existente: el importador no necesita consultar al CIP."""
    return PerfilIngeniero.objects.create(
        cip="000001",
        dni="12345678",
        nombres="JORGE",
        apellido_paterno="GUTIERREZ",
        apellido_materno="TORRES",
    )


@pytest.fixture
def catalogo():
    """Catálogos mínimos: municipalidad, tipo de liquidación y especialidad."""
    municipalidad = Municipalidad.objects.create(
        codigo="L1",
        nombre="MUNICIPALIDAD DE LIMA",
    )
    tipo_edificacion = TipoLiquidacion.objects.create(
        codigo="EDIFICACION",
        nombre="Edificación",
    )
    tipo_inspeccion = TipoLiquidacion.objects.create(
        codigo="INSPECCION_OBRA",
        nombre="Inspección de Obra",
    )
    especialidad = EspecialidadRevision.objects.create(
        slug="ingenieria-civil",
        nombre="Ingeniería Civil",
    )
    return {
        "municipalidad": municipalidad,
        "tipo_edificacion": tipo_edificacion,
        "tipo_inspeccion": tipo_inspeccion,
        "especialidad": especialidad,
    }


# ── Helpers ─────────────────────────────────────────────────────────────────────

def _payload(filas, prefix="form"):
    """Build the POST payload of a formset. A row without fields is blank."""
    data = {
        f"{prefix}-TOTAL_FORMS": str(len(filas)),
        f"{prefix}-INITIAL_FORMS": "0",
        f"{prefix}-MIN_NUM_FORMS": "0",
        f"{prefix}-MAX_NUM_FORMS": "1000",
    }
    for indice, fila in enumerate(filas):
        for campo, valor in fila.items():
            data[f"{prefix}-{indice}-{campo}"] = valor
    return data


def _fila_delegado(**overrides):
    fila = {
        "cip": "000001",
        "municipalidad_codigo": "L1",
        "tipo": "TITULAR",
        "tipo_liquidacion_codigo": "EDIFICACION",
        "especialidad_nombre": "Ingeniería Civil",
        "vigencia_inicio": "2026-09-01",
        "vigencia_fin": "2027-08-31",
    }
    fila.update(overrides)
    return fila


def _fila_inspector(**overrides):
    fila = {
        "cip": "000001",
        "categoria": "1",
        "tipo_liquidacion_codigo": "INSPECCION_OBRA",
        "especialidad_nombre": "Ingeniería Civil",
        "vigencia_inicio": "2026-08-01",
        "vigencia_fin": "2027-07-31",
    }
    fila.update(overrides)
    return fila


def _html(response):
    return response.content.decode("utf-8")


# ── 1. Autorización y renderizado de las grillas ────────────────────────────────


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_grilla_delegado_responde_200_con_las_columnas_del_importador(
    admin_client, catalogo
):
    """La grilla de delegados se renderiza y muestra las 7 columnas lógicas."""
    url = reverse("admin:liquidaciones_delegadooperacion_bulk")

    response = admin_client.get(url)

    assert response.status_code == 200
    html = _html(response)
    for columna in DELEGADO_BULK_CONFIG.columns:
        assert columna in html
    assert "municipalidad_codigo" in html
    assert "especialidad_nombre" in html


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_grilla_inspector_responde_200_con_las_columnas_del_importador(
    admin_client, catalogo
):
    """La grilla de inspectores se renderiza y muestra las 6 columnas lógicas."""
    url = reverse("admin:liquidaciones_inspectoroperacion_bulk")

    response = admin_client.get(url)

    assert response.status_code == 200
    html = _html(response)
    for columna in INSPECTOR_BULK_CONFIG.columns:
        assert columna in html


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_grilla_requiere_usuario_del_admin(client):
    """Sin sesión de staff la grilla redirige al login y no registra nada."""
    url = reverse("admin:liquidaciones_delegadooperacion_bulk")

    response = client.get(url)

    assert response.status_code == 302
    assert DelegadoOperacion.objects.count() == 0


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_grilla_muestra_la_guia_de_fechas_sin_bloquear(admin_client, catalogo):
    """La guía de vigencia se muestra, pero no restringe las fechas."""
    html = _html(admin_client.get(reverse("admin:liquidaciones_delegadooperacion_bulk")))
    assert "1 de septiembre" in html
    assert "31 de agosto" in html

    html = _html(admin_client.get(reverse("admin:liquidaciones_inspectoroperacion_bulk")))
    assert "1 de agosto" in html
    assert "31 de julio" in html


# ── 2. Filas en blanco y filas válidas ──────────────────────────────────────────


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_grilla_delegado_ignora_las_filas_en_blanco(admin_client, catalogo):
    """Una fila en blanco no se importa, pero no impide importar las demás."""
    url = reverse("admin:liquidaciones_delegadooperacion_bulk")

    response = admin_client.post(
        url,
        _payload([_fila_delegado(), {}, _fila_delegado(cip="000002", tipo="ALTERNO")]),
    )

    assert response.status_code == 200
    assert DelegadoOperacion.objects.count() == 2
    assert DelegadoOperacionPeriodo.objects.count() == 2


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_grilla_delegado_crea_operacion_y_periodo_via_el_resource(
    admin_client, catalogo
):
    """La fila válida se resuelve con el Resource: FKs correctos y período."""
    url = reverse("admin:liquidaciones_delegadooperacion_bulk")

    response = admin_client.post(url, _payload([_fila_delegado()]))

    assert response.status_code == 200
    operacion = DelegadoOperacion.objects.get()
    assert operacion.municipalidad == catalogo["municipalidad"]
    assert operacion.tipo_liquidacion == catalogo["tipo_edificacion"]
    assert operacion.especialidad_revision == catalogo["especialidad"]
    assert operacion.tipo == "TITULAR"
    assert operacion.delegado.perfil_ingeniero.cip == "000001"

    periodo = DelegadoOperacionPeriodo.objects.get()
    assert periodo.delegado_municipalidad == operacion
    assert str(periodo.periodo_inicio) == "2026-09-01"
    assert str(periodo.periodo_fin) == "2027-08-31"


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_grilla_inspector_crea_operacion_y_periodo_via_el_resource(
    admin_client, catalogo
):
    """La fila válida de inspectores se resuelve con el Resource."""
    url = reverse("admin:liquidaciones_inspectoroperacion_bulk")

    response = admin_client.post(url, _payload([_fila_inspector()]))

    assert response.status_code == 200
    operacion = InspectorOperacion.objects.get()
    assert operacion.tipo_liquidacion == catalogo["tipo_inspeccion"]
    assert operacion.especialidad_revision == catalogo["especialidad"]
    assert operacion.categoria == "1"
    assert operacion.numero_registro == "CAM11"

    periodo = InspectorOperacionPeriodo.objects.get()
    assert periodo.inspector_tipo_liquidacion == operacion
    assert str(periodo.periodo_inicio) == "2026-08-01"


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_grilla_acepta_fechas_fuera_del_rango_orientativo(
    admin_client, catalogo
):
    """La guía de fechas es informativa: no hay validación de rango."""
    url = reverse("admin:liquidaciones_delegadooperacion_bulk")

    response = admin_client.post(
        url,
        _payload(
            [
                _fila_delegado(
                    vigencia_inicio="2026-03-15",
                    vigencia_fin="2026-04-20",
                )
            ]
        ),
    )

    assert response.status_code == 200
    periodo = DelegadoOperacionPeriodo.objects.get()
    assert str(periodo.periodo_inicio) == "2026-03-15"
    assert str(periodo.periodo_fin) == "2026-04-20"


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_grilla_reingreso_actualiza_y_no_duplica(admin_client, catalogo):
    """El upsert del Resource se respeta: la misma fila no se duplica."""
    url = reverse("admin:liquidaciones_delegadooperacion_bulk")

    admin_client.post(url, _payload([_fila_delegado()]))
    admin_client.post(url, _payload([_fila_delegado(tipo="ALTERNO")]))

    assert DelegadoOperacion.objects.count() == 1
    assert DelegadoOperacion.objects.get().tipo == "ALTERNO"


# ── 3. Atomicidad: una fila inválida no deja datos parciales ────────────────────


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_grilla_delegado_revierte_la_carga_completa_si_una_fila_falla(
    admin_client, catalogo
):
    """Con una fila inválida no queda ninguna operación registrada."""
    url = reverse("admin:liquidaciones_delegadooperacion_bulk")

    response = admin_client.post(
        url,
        _payload(
            [
                _fila_delegado(),
                _fila_delegado(cip="999999", municipalidad_codigo="L1"),
            ]
        ),
    )

    assert response.status_code == 200
    assert DelegadoOperacion.objects.count() == 0
    assert DelegadoOperacionPeriodo.objects.count() == 0
    assert PerfilIngeniero.objects.count() == 0
    assert "999999" in _html(response)


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_grilla_inspector_revierte_la_carga_completa_si_una_fila_falla(
    admin_client, catalogo
):
    """Mismo comportamiento en la grilla de inspectores."""
    url = reverse("admin:liquidaciones_inspectoroperacion_bulk")

    response = admin_client.post(
        url,
        _payload(
            [
                _fila_inspector(),
                _fila_inspector(cip="999999"),
            ]
        ),
    )

    assert response.status_code == 200
    assert InspectorOperacion.objects.count() == 0
    assert InspectorOperacionPeriodo.objects.count() == 0
    assert "999999" in _html(response)


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_grilla_no_registra_nada_si_el_formulario_tiene_errores(
    admin_client, catalogo
):
    """Una categoría inválida es un error de formulario: no se importa nada."""
    url = reverse("admin:liquidaciones_inspectoroperacion_bulk")

    response = admin_client.post(
        url,
        _payload([_fila_inspector(categoria="9")]),
    )

    assert response.status_code == 200
    assert InspectorOperacion.objects.count() == 0


# ── 4. Plantilla XLSX ───────────────────────────────────────────────────────────


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_plantilla_delegado_tiene_encabezados_exactos_y_hoja_de_ejemplos(
    admin_client, catalogo
):
    """La plantilla lleva los encabezados exactos y las filas de ejemplo aparte."""
    url = reverse("admin:liquidaciones_delegadooperacion_bulk_plantilla")

    response = admin_client.get(url)

    assert response.status_code == 200
    assert response["Content-Type"] == XLSX_CONTENT_TYPE

    libro = load_workbook(BytesIO(response.content))
    assert libro.sheetnames == ["Plantilla", "Ejemplo y notas", "Catálogos"]

    plantilla = libro["Plantilla"]
    encabezados = [celda.value for celda in plantilla[1]]
    assert encabezados == list(DELEGADO_BULK_CONFIG.columns)
    assert encabezados == list(DelegadoOperacionResource.IMPORT_COLUMNS)
    # La hoja de importación NO contiene datos: las filas de ejemplo viven en
    # la otra hoja para que nunca se importen por error.
    assert plantilla.max_row == 1

    ejemplos = libro["Ejemplo y notas"]
    texto = "\n".join(
        str(celda.value)
        for fila in ejemplos.iter_rows()
        for celda in fila
        if celda.value is not None
    )
    assert len(DELEGADO_BULK_CONFIG.ejemplos) == 4
    assert "058975" in texto
    assert "HABILITACION URBANA" in texto
    assert "ALTERNO" in texto
    assert "1 de septiembre" in texto
    assert "31 de agosto" in texto

    catalogos = libro["Catálogos"]
    texto_catalogos = "\n".join(
        str(celda.value)
        for fila in catalogos.iter_rows()
        for celda in fila
        if celda.value is not None
    )
    assert "L1" in texto_catalogos
    assert "MUNICIPALIDAD DE LIMA" in texto_catalogos
    assert "Ingeniería Civil" in texto_catalogos
    assert "EDIFICACION" in texto_catalogos


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_plantilla_inspector_tiene_encabezados_exactos_y_hoja_de_ejemplos(
    admin_client, catalogo
):
    """La plantilla de inspectores usa los encabezados de su propio Resource."""
    url = reverse("admin:liquidaciones_inspectoroperacion_bulk_plantilla")

    response = admin_client.get(url)

    assert response.status_code == 200
    assert response["Content-Type"] == XLSX_CONTENT_TYPE

    libro = load_workbook(BytesIO(response.content))
    assert libro.sheetnames == ["Plantilla", "Ejemplo y notas", "Catálogos"]

    plantilla = libro["Plantilla"]
    encabezados = [celda.value for celda in plantilla[1]]
    assert encabezados == list(INSPECTOR_BULK_CONFIG.columns)
    assert encabezados == list(InspectorOperacionResource.IMPORT_COLUMNS)
    assert plantilla.max_row == 1

    ejemplos = libro["Ejemplo y notas"]
    texto = "\n".join(
        str(celda.value)
        for fila in ejemplos.iter_rows()
        for celda in fila
        if celda.value is not None
    )
    assert len(INSPECTOR_BULK_CONFIG.ejemplos) == 4
    for categoria in ("1", "2", "3", "4"):
        assert categoria in texto
    assert "EDIFICACIONES" in texto
    assert "1 de agosto" in texto
    assert "31 de julio" in texto


# ── 5. Enlaces del changelist y paridad de columnas ─────────────────────────────


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_changelist_de_operaciones_expone_los_enlaces_de_alta_masiva(
    admin_client, catalogo
):
    """Cada changelist ofrece la entrada al alta masiva y a la plantilla."""
    for modelo, prefijo in (
        ("liquidaciones_delegadooperacion", "liquidaciones_delegadooperacion"),
        ("liquidaciones_inspectoroperacion", "liquidaciones_inspectoroperacion"),
    ):
        url = reverse(f"admin:{modelo}_changelist")

        response = admin_client.get(url)

        assert response.status_code == 200, modelo
        html = _html(response)
        assert reverse(f"admin:{prefijo}_bulk") in html
        assert reverse(f"admin:{prefijo}_bulk_plantilla") in html
        # El alta por objeto sigue deshabilitada: no hay vía no controlada.
        assert "Alta masiva" in html


def test_las_columnas_del_form_coinciden_con_el_resource():
    """Paridad anti-drift: grilla, dataset y Resource comparten columnas."""
    assert list(DelegadoOperacionBulkFormSet().forms[0].fields) == list(
        DelegadoOperacionResource.IMPORT_COLUMNS
    )
    assert list(InspectorOperacionBulkFormSet().forms[0].fields) == list(
        InspectorOperacionResource.IMPORT_COLUMNS
    )
