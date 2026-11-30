"""
Tests del admin de ENTIDADES.

Cubren dos comportamientos del back office:

1. La navegación (sidebar del admin) expone únicamente ``Municipalidades`` y
   ``Entidades`` bajo la app ``ENTIDADES`` y ya no muestra los grupos de
   RH / Finanzas.
2. El changelist de ``Municipalidades`` responde 200. Antes devolvía 500 con
   ``TypeError: object of type 'CallableChoiceIterator' has no len()`` porque
   ``Municipalidad.provincia`` / ``Municipalidad.distrito`` son FKs con
   ``choices`` callable y el filtro relacional de Django hace ``len()`` sobre
   ese iterador.
"""

import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse

from modules.entidades.domain.models import (
    Municipalidad,
    UbigeoDepartamento,
    UbigeoDistrito,
    UbigeoProvincia,
)

pytestmark = pytest.mark.django_db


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
        username="admin_entidades",
        password="admin-pass-123",
        email="admin@example.com",
    )
    client.force_login(admin_user)
    return client


@pytest.fixture
def ubigeo():
    """Un departamento, una provincia y un distrito."""
    departamento = UbigeoDepartamento.objects.create(nombre="LIMA")
    provincia = UbigeoProvincia.objects.create(
        nombre="LIMA",
        departamento=departamento,
    )
    distrito = UbigeoDistrito.objects.create(
        nombre="MIRAFLORES",
        provincia=provincia,
        ubigeo="150101",
    )
    return {
        "departamento": departamento,
        "provincia": provincia,
        "distrito": distrito,
    }


# ---------------------------------------------------------------------------
# 1. Changelist de Municipalidades (fix del 500)
# ---------------------------------------------------------------------------


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_municipalidad_changelist_responde_200(admin_client):
    """El changelist de Municipalidades no debe reventar al construir filtros."""
    url = reverse("admin:entidades_municipalidad_changelist")

    response = admin_client.get(url)

    assert response.status_code == 200


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_municipalidad_changelist_filtra_por_provincia(admin_client, ubigeo):
    """El filtro por provincia debe funcionar (no solo no romper)."""
    con_provincia = Municipalidad.objects.create(
        codigo="L1",
        nombre="MUNICIPALIDAD PROVINCIAL",
        provincia=ubigeo["provincia"],
    )
    sin_provincia = Municipalidad.objects.create(
        codigo="L2",
        nombre="MUNICIPALIDAD DISTRITAL",
        distrito=ubigeo["distrito"],
    )
    url = reverse("admin:entidades_municipalidad_changelist")

    response = admin_client.get(url, {"provincia__id__exact": str(ubigeo["provincia"].pk)})

    assert response.status_code == 200
    assert list(response.context["cl"].queryset) == [con_provincia]
    assert sin_provincia not in response.context["cl"].queryset


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_municipalidad_add_guarda_la_provincia(admin_client, ubigeo):
    """El formulario debe poder guardar la relación (FK con choices callable)."""
    url = reverse("admin:entidades_municipalidad_add")

    response = admin_client.post(
        url,
        {
            "codigo": "L1",
            "nombre": "MUNICIPALIDAD PROVINCIAL",
            "provincia": str(ubigeo["provincia"].pk),
            "_save": "Save",
        },
    )

    assert response.status_code == 302
    municipalidad = Municipalidad.objects.get(codigo="L1")
    assert municipalidad.provincia == ubigeo["provincia"]


@override_settings(
    STORAGES={"staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)
def test_ubigeo_changelists_responden_200(admin_client):
    """Los changelists de ubigeo también deben seguir funcionando."""
    for nombre in (
        "entidades_ubigeodepartamento_changelist",
        "entidades_ubigeoprovincia_changelist",
        "entidades_ubigeodistrito_changelist",
    ):
        response = admin_client.get(reverse(f"admin:{nombre}"))
        assert response.status_code == 200, nombre


# ---------------------------------------------------------------------------
# 2. Navegación del admin
# ---------------------------------------------------------------------------


def test_admin_index_muestra_solo_municipalidades_y_entidades(admin_client):
    """Bajo ENTIDADES sólo deben quedar Municipalidades y Entidades."""
    response = admin_client.get(reverse("admin:index"))

    assert response.status_code == 200
    entidades = next(
        app for app in response.context["app_list"] if app["app_label"] == "entidades"
    )
    visibles = {model["object_name"] for model in entidades["models"]}

    assert visibles == {"Municipalidad", "Entidad"}


def test_admin_index_oculta_los_grupos_de_rh_y_finanzas(admin_client):
    """Los grupos RH/Finanzas no deben aparecer en el sidebar."""
    response = admin_client.get(reverse("admin:index"))

    app_list = response.context["app_list"]
    nombres_app = {app["name"] for app in app_list}
    labels_app = {app["app_label"] for app in app_list}

    for grupo in (
        "RH Inspector",
        "RH Delegado",
        "Repartición Estacional",
        "Impuestos y Tasas",
        "Descuentos Inspector",
    ):
        assert grupo not in nombres_app

    assert "finanzas" not in labels_app


def test_admin_index_conserva_las_secciones_de_vigencia(admin_client):
    """Ocultar RH/Finanzas no debe eliminar la sección de Vigencias."""
    response = admin_client.get(reverse("admin:index"))

    app_list = response.context["app_list"]
    vigencias = next((app for app in app_list if app["app_label"] == "vigencias"), None)

    assert vigencias is not None
    assert vigencias["models"]


def test_modelos_ocultos_siguen_siendo_alcanzables_por_url_directa(admin_client):
    """Ocultar del sidebar no desregistra el modelo: la URL directa sigue viva."""
    response = admin_client.get(reverse("admin:entidades_banco_changelist"))

    assert response.status_code == 200
