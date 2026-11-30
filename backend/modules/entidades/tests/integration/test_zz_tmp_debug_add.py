"""Throwaway: debug the Municipalidad add form."""
import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from modules.entidades.domain.models import (
    Municipalidad,
    UbigeoDepartamento,
    UbigeoDistrito,
    UbigeoProvincia,
)


@pytest.mark.django_db
def test_debug_add(client, settings):
    settings.STORAGES = {
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
    }
    user_model = get_user_model()
    admin_user = user_model.objects.create_superuser(
        username="admin_dbg", password="admin-pass-123", email="a@example.com"
    )
    client.force_login(admin_user)

    depto = UbigeoDepartamento.objects.create(nombre="LIMA")
    prov = UbigeoProvincia.objects.create(nombre="LIMA", departamento=depto)
    dist = UbigeoDistrito.objects.create(
        nombre="MIRAFLORES", provincia=prov, ubigeo="150101"
    )

    url = reverse("admin:entidades_municipalidad_add")
    response = client.post(
        url,
        {
            "codigo": "L1",
            "nombre": "MUNICIPALIDAD PROVINCIAL",
            "provincia": str(prov.pk),
            "_save": "Save",
        },
    )
    print("\nSTATUS:", response.status_code)
    if response.status_code == 200:
        print("FORM ERRORS:", response.context["adminform"].form.errors)
        for fs in response.context.get("inline_admin_formsets", []):
            print("INLINE", fs.opts.verbose_name, fs.formset.errors,
                  [f.errors for f in fs.formset.forms])
    print("OBJECTS:", list(Municipalidad.objects.values()))
    print("prov.pk:", prov.pk, "depto.pk:", depto.pk)
    from django import forms as djforms

    f = djforms.ModelChoiceField(queryset=UbigeoProvincia.objects.all())
    try:
        print("CLEAN str:", f.clean(str(prov.pk)))
    except Exception as exc:  # noqa: BLE001
        print("CLEAN str ERROR:", repr(exc))
    try:
        print("CLEAN uuid:", f.clean(prov.pk))
    except Exception as exc:  # noqa: BLE001
        print("CLEAN uuid ERROR:", repr(exc))
    print("get by str pk:", UbigeoProvincia.objects.get(pk=str(prov.pk)))
    form = response.context.get("adminform")
    if form is not None:
        campo = form.form.fields.get("provincia")
        print("campo:", type(campo))
        print("campo required:", getattr(campo, "required", None))
        print("campo empty_label:", getattr(campo, "empty_label", None))
        try:
            print("campo.clean(str):", campo.clean(str(prov.pk)))
        except Exception as exc:  # noqa: BLE001
            print("campo.clean ERROR:", repr(exc))
    assert dist is not None
