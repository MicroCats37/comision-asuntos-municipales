from django.db import models


class VigenciaQuerySet(models.QuerySet):
    """QuerySet for VigenciaModel with filtering by date."""

    def vigentes(self, fecha=None):
        """
        Return objects that are currently valid (vigentes).

        Args:
            fecha: Optional date to check against. Defaults to today.
        """
        from datetime import date

        if fecha is None:
            fecha = date.today()

        return self.filter(
            models.Q(periodo_fin__isnull=True)
            | models.Q(periodo_fin__gte=fecha),
            periodo_inicio__lte=fecha,
        )

    def vigente(self, fecha=None):
        """
        Return the newest single record vigente at fecha, or None.

        Args:
            fecha: Optional date to check against. Defaults to today.

        Returns:
            A single model instance or None.
        """
        return self.vigentes(fecha).order_by("-periodo_inicio", "pk").first()


class VigenciaManager(models.Manager):
    """Manager for VigenciaModel."""

    def get_queryset(self):
        return VigenciaQuerySet(self.model, using=self._db)

    def vigentes(self, fecha=None):
        """Proxy to VigenciaQuerySet.vigentes()."""
        return self.get_queryset().vigentes(fecha=fecha)

    def vigente(self, fecha=None):
        """Proxy to VigenciaQuerySet.vigente()."""
        return self.get_queryset().vigente(fecha=fecha)


class VigenciaModel(models.Model):
    """
    Abstract base model for objects with a validity period (vigencia).

    Attributes:
        periodo_inicio: Start date of the validity period.
        periodo_fin: End date of the validity period (optional, null means ongoing).
        vigencia_scope_fields: Fields that partition the table into independent
            validity scopes. Rows sharing the same scope values may not overlap
            in time; an empty tuple means the whole table is one global scope.
            The same declaration drives the runtime overlap validation and the
            database exclusion constraint, so both can never disagree.
    """

    #: Scope key — override in concrete models (see core_application.vigencia).
    vigencia_scope_fields: tuple = ()

    periodo_inicio = models.DateField(verbose_name="Periodo de Inicio")
    periodo_fin = models.DateField(
        null=True, blank=True, verbose_name="Periodo de Fin"
    )

    objects = VigenciaManager()

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=models.Q(periodo_fin__isnull=True)
                | models.Q(periodo_inicio__lte=models.F("periodo_fin")),
                name="vigencia_rango_valido",
            ),
        ]


class AutoNumeroModel(models.Model):
    """
    Abstract base model for objects with automatic sequential numbering.

    The `numero` field is auto-incremented on save to the next available
    sequential integer based on existing records.
    """

    numero = models.PositiveIntegerField(
        verbose_name="Numero",
        help_text="Numero asignado automaticamente por el sistema.",
        null=True,
        blank=True,
        db_index=True,
    )

    class Meta:
        abstract = True

    def get_autonumero_queryset(self):
        """Return the records that participate in this model's sequence.

        Eliminated liquidations are excluded because ``eliminar_liquidacion``
        releases their ``numero`` (sets it to NULL); keeping them would make
        the sequence read an already-freed number.
        """
        queryset = self.__class__.objects.all()
        legacy_lookup = getattr(self, "autonumero_legacy_lookup", None)
        if legacy_lookup:
            queryset = queryset.filter(**{legacy_lookup: False})
            parent = legacy_lookup.split("__")[0]
            queryset = queryset.filter(**{f"{parent}__eliminado": False})
        return queryset.exclude(numero__isnull=True)

    def save(self, *args, **kwargs):
        """Auto-increment `numero` to the next sequential value on first save."""
        if (
            self._state.adding
            and getattr(self, "numero", None) is None
            and not getattr(self, "_skip_autonumero", False)
        ):
            # Max() ignores NULL, so a released numero can never win.
            last = self.get_autonumero_queryset().aggregate(
                models.Max("numero")
            )["numero__max"]
            self.numero = (last or 0) + 1
        super().save(*args, **kwargs)
