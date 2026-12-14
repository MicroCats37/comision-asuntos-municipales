from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

from modules.liquidaciones.management.commands import import_legacy_inspeccion_obra as command_module


def test_solo_recalcular_actualiza_importes_sin_tocar_desglose(monkeypatch, tmp_path):
    row = SimpleNamespace(
        id_val=123,
        fecha=date(2020, 1, 1),
        subtotal=Decimal("100.00"),
        row_index=2,
        nroexpdte="EXP-123",
    )
    liquidacion = SimpleNamespace(
        sub_total=Decimal("100.00"),
        total=Decimal("118.00"),
        uit_snapshot=None,
        uit_id=None,
        save=Mock(),
    )
    inspeccion = SimpleNamespace(liquidacion=liquidacion)
    queryset = Mock()
    queryset.filter.return_value.first.return_value = inspeccion
    manager = Mock()
    manager.select_related.return_value = queryset

    monkeypatch.setattr(command_module, "__file__", str(tmp_path / "a/b/c/d/e/f.py"))
    monkeypatch.setattr(command_module, "_read_tsv", lambda _: ([], [["row"]]))
    monkeypatch.setattr(command_module, "_parse_row", lambda *_: (row, None))
    monkeypatch.setattr(command_module, "_uit_vigente_en_fecha", lambda _: 5100)
    monkeypatch.setattr(
        command_module,
        "_importes_por_logica",
        lambda *_: (Decimal("120.00"), Decimal("141.60")),
    )
    monkeypatch.setattr(command_module.LiquidacionInspeccionObra, "objects", manager)
    ensure_uit = Mock(return_value=None)
    monkeypatch.setattr(
        command_module._LegacyVisitasCore,
        "ensure_uit_for_legacy",
        ensure_uit,
    )
    completar_desglose = Mock()
    monkeypatch.setattr(
        command_module,
        "_completar_desglose_de_legado",
        completar_desglose,
    )
    command = SimpleNamespace(dry_run=False, _log=Mock())

    recalculadas = command_module._recalcular_solo_importes(
        command,
        tmp_path / "source.csv",
    )

    assert recalculadas == 1
    assert liquidacion.sub_total == Decimal("120.00")
    assert liquidacion.total == Decimal("141.60")
    liquidacion.save.assert_called_once_with(
        update_fields=["sub_total", "total", "uit_snapshot", "uit_id", "updated_at"]
    )
    completar_desglose.assert_not_called()
