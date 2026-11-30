"""
General presentation schemas — Cabeceras y metadatos comunes a todo tipo de liquidación.
"""
from core.types import BaseSchema
from ninja import Field
from pydantic import field_validator
from typing import Optional
import uuid
from modules.liquidaciones.domain.constants import (
    MAX_REVISIONES,
    NUMERO_REVISION_PERMITIDOS,
)
from modules.liquidaciones.presentation.schemas.delegado.delegado_batch_schemas import (
    LiquidacionDelegadoEnGeneralOut,
)
from modules.liquidaciones.presentation.schemas.liquidacion_general.comprobante_schemas import (
    LiquidacionComprobanteOutput,
)

# --- Entidad & Proyecto (In/Out) ---
class EntidadInlineSchema(BaseSchema):
    tipo_documento: Optional[str] = Field(None, description="Tipo de documento (RUC/DNI)")
    numero_documento: str = Field(..., description="Número de documento")
    razon_social: str = Field(..., description="Razón social o nombres")

class ProyectoCotizarSchema(BaseSchema):
    denominacion: Optional[str] = Field(None, description="Denominación del proyecto (opcional)")
    nombre_propietario: str = Field(..., description="Nombre del propietario")
    direccion: str = Field(..., description="Dirección del proyecto")
    urbanizacion: Optional[str] = Field(None, description="Urbanización o habilitación urbana del proyecto")
    distrito_id: Optional[uuid.UUID] = Field(None, description="ID del distrito (opcional, nullable en ORM)")
    entidad: EntidadInlineSchema = Field(..., description="Entidad propietaria")

class DepartamentoOutput(BaseSchema):
    """Departamento del distrito."""
    id: uuid.UUID = Field(..., description="ID del departamento")
    nombre: str = Field(..., description="Nombre del departamento")


class ProvinciaOutput(BaseSchema):
    """Provincia del distrito."""
    id: uuid.UUID = Field(..., description="ID de la provincia")
    nombre: str = Field(..., description="Nombre de la provincia")


class DistritoOutput(BaseSchema):
    """Distrito del proyecto (con provincia y departamento anidados)."""
    id: uuid.UUID = Field(..., description="ID del distrito")
    nombre: str = Field(..., description="Nombre del distrito")
    ubigeo: Optional[str] = Field(None, description="Código ubigeo")
    provincia: Optional[ProvinciaOutput] = Field(None, description="Provincia del distrito")
    departamento: Optional[DepartamentoOutput] = Field(None, description="Departamento del distrito")


class ProyectoOutput(BaseSchema):
    id: uuid.UUID = Field(..., description="ID del proyecto")
    nombre_propietario: str = Field(..., description="Nombre del propietario")
    direccion: str = Field(..., description="Dirección del propietario")
    urbanizacion: Optional[str] = Field(None, description="Urbanización o habilitación urbana del proyecto")
    distrito: Optional[DistritoOutput] = Field(None, description="Distrito del proyecto")
    entidad: Optional[EntidadInlineSchema] = Field(
        None,
        description=(
            "Entidad propietaria. Es null cuando el proyecto no tiene identidad "
            "completa: los registros legacy pueden tener el número de documento o "
            "la razón social incompletos, y en ese caso no se inventa ningún valor "
            "placeholder."
        ),
    )

# --- Contacto (In/Out) ---
class ContactoInlineSchema(BaseSchema):
    """Contacto principal de la liquidación — se crea inline como el proyecto."""
    nombres: str = Field(..., description="Nombres del contacto")
    apellidos: Optional[str] = Field(None, description="Apellidos del contacto")
    dni: Optional[str] = Field(None, description="DNI del contacto")
    cargo: Optional[str] = Field(None, description="Cargo del contacto")
    telefono: Optional[str] = Field(None, description="Teléfono del contacto")
    celular: Optional[str] = Field(None, description="Celular del contacto")
    email: Optional[str] = Field(None, description="Email del contacto")

class ContactoOutput(BaseSchema):
    """Contacto principal anidado en la respuesta."""
    id: uuid.UUID = Field(..., description="ID del contacto")
    nombres: Optional[str] = Field(None, description="Nombres del contacto")
    apellidos: Optional[str] = Field(None, description="Apellidos del contacto")
    dni: Optional[str] = Field(None, description="DNI del contacto")
    cargo: Optional[str] = Field(None, description="Cargo del contacto")
    telefono: Optional[str] = Field(None, description="Teléfono del contacto")
    celular: Optional[str] = Field(None, description="Celular del contacto")
    email: Optional[str] = Field(None, description="Email del contacto")


# --- Variables Financieras ---
class VariablesFinancierasNulasOut(BaseSchema):
    igv: Optional[dict] = Field(None, description="IGV nulo")
    uit: Optional[dict] = Field(None, description="UIT nulo")

class VariablesFinancierasBasicasOut(BaseSchema):
    igv: dict = Field(..., description="Objeto con valor y metadata del IGV vigente aplicado")
    uit: dict = Field(..., description="Objeto con valor y metadata de la UIT vigente aplicada")

# --- Mixins para composición de schemas ---

class LiquidacionRelacionadaMixin(BaseSchema):
    """
    Mixin base para inputs de /relacionada y /nueva-revision.

    Provee el campo `liquidacion_previa_id` que vincula la nueva liquidación
    a una liquidación previa existente en el mismo grupo de relación.

    Colocado aquí siguiendo el contrato SCHEMA_DRY_INTENTION de composición
    sobre herencia — este mixin se combina con los schemas de entrada
    (general + específica) para formar los payloads de endpoints relacionados.
    """
    liquidacion_previa_id: uuid.UUID = Field(
        ...,
        description="ID de la liquidación previa a la cual esta liquidación está relacionada",
    )


# --- Bloque de contrato: número de revisión ----------------------------------

def _validar_numero_revision(valor: int) -> int:
    """
    Valida que el número de revisión pertenezca al conjunto permitido.

    Única fuente de verdad de la validación: el conjunto permitido vive en
    `domain/constants.py` (`NUMERO_REVISION_PERMITIDOS`), acotado por `MAX_REVISIONES`.

    Args:
        valor: Número de revisión recibido del cliente.

    Returns:
        El mismo valor recibido, si es válido.

    Raises:
        ValueError: Si el valor no pertenece al conjunto permitido {1, 3, 5}.
    """
    if valor not in NUMERO_REVISION_PERMITIDOS:
        permitidos = ", ".join(str(v) for v in NUMERO_REVISION_PERMITIDOS)
        raise ValueError(
            f"numero_revision debe ser uno de: {permitidos} (máximo {MAX_REVISIONES})."
        )
    return valor


class NumeroRevisionRequeridoMixin(BaseSchema):
    """
    Bloque de contrato: `numero_revision` obligatorio (creación / relacionada / nueva revisión).

    El número de revisión es una clasificación editable elegida por el usuario: el
    frontend siempre lo envía y el backend solo valida que pertenezca al conjunto
    permitido {1, 3, 5} (nunca por encima de `MAX_REVISIONES`). El backend nunca lo
    deriva ni lo recalcula.

    Composición sobre herencia (contrato SCHEMA_DRY_INTENTION): este bloque se combina
    con los inputs de los tipos con revisión (Edificaciones, Habilitación Urbana,
    Mecánica de Suelos, Taludes, Impacto Vial).

    Inspección de Obra queda fuera de este bloque: es estructuralmente revision-less
    y permanece fija en revisión 1.
    """
    numero_revision: int = Field(
        ...,
        ge=1,
        le=MAX_REVISIONES,
        description="Número de revisión (1, 3 o 5) elegido por el usuario.",
    )

    @field_validator("numero_revision")
    @classmethod
    def _validate_numero_revision(cls, valor: int) -> int:
        return _validar_numero_revision(valor)


class NumeroRevisionOpcionalMixin(BaseSchema):
    """
    Bloque de contrato: `numero_revision` opcional (PATCH).

    Mismo conjunto permitido que `NumeroRevisionRequeridoMixin`, pero opcional: si se
    omite, se conserva el valor almacenado.
    """
    numero_revision: Optional[int] = Field(
        None,
        ge=1,
        le=MAX_REVISIONES,
        description="Número de revisión (1, 3 o 5) — opcional; si se omite se conserva el actual.",
    )

    @field_validator("numero_revision")
    @classmethod
    def _validate_numero_revision(cls, valor: Optional[int]) -> Optional[int]:
        if valor is None:
            return None
        return _validar_numero_revision(valor)


# --- Liquidacion General (Cabecera base) ---
class LiquidacionGeneralRevisionIn(BaseSchema):
    municipalidad_id: uuid.UUID = Field(..., description="ID de la municipalidad")
    expediente: Optional[str] = Field(None, description="Número de expediente")
    observacion: Optional[str] = Field(None, description="Observación opcional")
    denominacion_de_proyecto: Optional[str] = Field(None, description="Denominación del proyecto (opcional)")
    proyecto: ProyectoCotizarSchema = Field(..., description="Datos del proyecto")
    contacto: Optional[ContactoInlineSchema] = Field(None, description="Contacto principal (se crea inline)")


class EntidadUpdateSchema(BaseSchema):
    """
    Partial update schema for nested Entidad inside Proyecto update.
    Only used within LiquidacionGeneralUpdateIn.proyecto.

    Rules:
    - tipo_documento + numero_documento: if numero_documento changes, triggers
      find-or-create Entidad and FK reassignment on Proyecto.
    - razon_social: updates Proyecto.entidad_razon_social snapshot only.
    - NEVER mutates an existing Entidad row.
    """
    tipo_documento: Optional[str] = Field(None, description="Tipo de documento (RUC/DNI)")
    numero_documento: Optional[str] = Field(None, description="Número de documento")
    razon_social: Optional[str] = Field(None, description="Razón social (actualiza snapshot en Proyecto)")


class ProyectoUpdateSchema(BaseSchema):
    """
    Partial update schema for Proyecto during liquidacion PATCH.
    All fields are optional — only provided fields are updated.

    Editable fields: nombre_propietario, direccion, distrito_id,
    urbanizacion, entidad (nested EntidadUpdateSchema).

    Excluded (not editable via PATCH):
    - entidad FK directly (use nested entidad update instead)
    - municipalidad_id (belongs to LiquidacionGeneral, not Proyecto)
    """
    nombre_propietario: Optional[str] = Field(None, description="Nombre del propietario")
    direccion: Optional[str] = Field(None, description="Dirección del proyecto")
    urbanizacion: Optional[str] = Field(None, description="Urbanización o habilitación urbana")
    distrito_id: Optional[uuid.UUID] = Field(None, description="ID del distrito")
    entidad: Optional[EntidadUpdateSchema] = Field(None, description="Entidad propietaria (parcial)")


class LiquidacionEliminarIn(BaseSchema):
    """Payload for PATCH /liquidaciones/generales/{id}/eliminar — marks a liquidacion as eliminated/anulled."""
    motivo: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="Motivo obligatorio de la eliminación/anulación (auditable).",
    )

    @field_validator("motivo")
    @classmethod
    def validar_motivo(cls, value: str) -> str:
        motivo = value.strip()
        if not motivo:
            raise ValueError("El motivo de eliminación es obligatorio.")
        return motivo


class LiquidacionGeneralUpdateIn(NumeroRevisionOpcionalMixin):
    """
    Schema for PATCH updates to general liquidacion fields.

    Only editable while estado == PENDIENTE.
    General fields: expediente, observacion, denominacion_de_proyecto, contacto.

    Proyecto y municipalidad son editables en cualquier revisión PENDIENTE.

    `numero_revision` es editable (opcional) y debe pertenecer al conjunto permitido
    {1, 3, 5} — ver `NumeroRevisionOpcionalMixin`.

    Excludes: estado, tipo_liquidacion, sub_total, total, igv, uit,
    fecha_registro (those require explicit state transitions or recalculation).
    """
    expediente: Optional[str] = Field(None, description="Número de expediente")
    observacion: Optional[str] = Field(None, description="Observación")
    denominacion_de_proyecto: Optional[str] = Field(None, description="Denominación del proyecto (opcional)")
    contacto: Optional[ContactoInlineSchema] = Field(None, description="Contacto principal (opcional)")

    municipalidad_id: Optional[uuid.UUID] = Field(
        None,
        description="ID de municipalidad",
    )
    proyecto: Optional[ProyectoUpdateSchema] = Field(
        None,
        description="Datos del proyecto (parcial)",
    )

class UsuarioCreadorOutput(BaseSchema):
    """Usuario creador completo (no solo id)."""
    id: uuid.UUID = Field(..., description="ID del usuario creador")
    nombres: Optional[str] = Field(None, description="Nombres del usuario")
    apellidos: Optional[str] = Field(None, description="Apellidos del usuario")
    email: Optional[str] = Field(None, description="Email del usuario")
    dni: Optional[str] = Field(None, description="DNI del usuario")
    username: Optional[str] = Field(None, description="Username del usuario")


class MunicipalidadOutput(BaseSchema):
    """Municipalidad en la respuesta de liquidación."""
    id: uuid.UUID = Field(..., description="ID de la municipalidad")
    codigo: str = Field(..., description="Código de la municipalidad")
    nombre: str = Field(..., description="Nombre de la municipalidad")


class IgvOutput(BaseSchema):
    """IGV aplicado en la liquidación."""
    id: uuid.UUID = Field(..., description="ID del IGV")
    valor: float = Field(..., description="Tasa IGV (0.18 = 18%)")
    periodo_inicio: Optional[str] = Field(None, description="Inicio de vigencia")


class UitOutput(BaseSchema):
    """UIT aplicada en la liquidación."""
    id: uuid.UUID = Field(..., description="ID de la UIT")
    valor: float = Field(..., description="Valor UIT en soles")
    periodo_inicio: Optional[str] = Field(None, description="Inicio de vigencia")


class TipoLiquidacionOutput(BaseSchema):
    """Tipo de liquidacion en la respuesta — solo codigo y nombre, sin id."""
    codigo: str = Field(..., description="Código del tipo de liquidación")
    nombre: str = Field(..., description="Nombre del tipo de liquidación")


class LiquidacionGeneralOutput(BaseSchema):
    id: uuid.UUID = Field(..., description="ID de la liquidación general")
    estado: Optional[str] = Field(None, description="Estado de la liquidación: PENDIENTE (editable) o PAGADA (bloqueada)")
    municipalidad: MunicipalidadOutput = Field(..., description="Municipalidad de la liquidación")
    usuario_creador: Optional[UsuarioCreadorOutput] = Field(None, description="Usuario creador")
    fecha_registro: str = Field(..., description="Fecha de registro")
    expediente: Optional[str] = Field(None, description="Número de expediente")
    observacion: Optional[str] = Field(None, description="Observación")
    numero_revision: int = Field(..., description="Número de revisión")
    sub_total: float = Field(..., description="Subtotal")
    total: float = Field(..., description="Total")
    legacy: bool = Field(False, description="Indica si la liquidación fue migrada del sistema legacy")
    codigo_cta: Optional[str] = Field(None, description="Código de cuenta associated con el tipo de liquidación (output only)")
    igv: Optional[IgvOutput] = Field(None, description="IGV aplicado")
    uit: Optional[UitOutput] = Field(None, description="UIT aplicada")
    proyecto: ProyectoOutput = Field(..., description="Datos del proyecto")
    contacto: Optional[ContactoOutput] = Field(None, description="Contacto principal")
    tipo_liquidacion: Optional[TipoLiquidacionOutput] = Field(None, description="Tipo de liquidación (codigo y nombre)")
    delegados: list[LiquidacionDelegadoEnGeneralOut] = Field(default_factory=list, description="Delegados asociados a la liquidación (estructura datos + delegado)")
    comprobantes: list[LiquidacionComprobanteOutput] = Field(default_factory=list, description="Todos los comprobantes de la liquidación (el activo tiene activo=True)")
    denominacion_de_proyecto: Optional[str] = Field(None, description="Denominación del proyecto a nivel de liquidación")
    eliminado: bool = Field(False, description="Indica si la liquidación ha sido eliminada/anulada")
    fecha_eliminacion: Optional[str] = Field(None, description="Fecha y hora de eliminación/anulación")
    motivo_eliminacion: Optional[str] = Field(None, max_length=500, description="Motivo auditable de la eliminación/anulación")
    modo_calculo: str = Field("TARIFA", description="Modo de cálculo: TARIFA (normal por tarifa) o MANUAL (valores ingresados directamente)")


# Rebuild forward refs now that LiquidacionDelegadoEnGeneralOut has its delegated forward ref resolved
LiquidacionGeneralOutput.model_rebuild()
