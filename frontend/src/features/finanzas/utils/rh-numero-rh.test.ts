import { describe, expect, it } from "vitest";
import { ordenarPorNumeroRh, ordinalNumeroRh } from "./rh-numero-rh";

describe("ordinalNumeroRh", () => {
  it("interpreta solo los enteros como ordinales", () => {
    expect(ordinalNumeroRh("1")).toBe(1);
    expect(ordinalNumeroRh(" 12 ")).toBe(12);
    expect(ordinalNumeroRh("RH-001")).toBeNull();
    expect(ordinalNumeroRh("")).toBeNull();
    expect(ordinalNumeroRh(null)).toBeNull();
    expect(ordinalNumeroRh(undefined)).toBeNull();
  });
});

describe("ordenarPorNumeroRh", () => {
  it("ordena los ordinales numéricos de menor a mayor", () => {
    const items = [{ n: "10" }, { n: "2" }, { n: "1" }];

    expect(ordenarPorNumeroRh(items, (item) => item.n)).toEqual([
      { n: "1" },
      { n: "2" },
      { n: "10" },
    ]);
  });

  it("deja las etiquetas y los vacíos al final, conservando su orden", () => {
    const items = [
      { n: "RH-002" },
      { n: "2" },
      { n: null },
      { n: "1" },
      { n: "RH-001" },
    ];

    expect(ordenarPorNumeroRh(items, (item) => item.n)).toEqual([
      { n: "1" },
      { n: "2" },
      { n: "RH-002" },
      { n: null },
      { n: "RH-001" },
    ]);
  });

  it("desempata de forma estable cuando el numero_rh coincide", () => {
    const items = [
      { id: "a", n: "1" },
      { id: "b", n: "1" },
      { id: "c", n: "1" },
    ];

    expect(
      ordenarPorNumeroRh(items, (item) => item.n).map((item) => item.id),
    ).toEqual(["a", "b", "c"]);
  });

  it("usa el desempate numérico cuando se entrega y conserva el orden original si empata", () => {
    const items = [
      { id: "a", n: "1", liq: 30 },
      { id: "b", n: "1", liq: 10 },
      { id: "c", n: "1", liq: 10 },
      { id: "d", n: "1", liq: null },
    ];

    expect(
      ordenarPorNumeroRh(
        items,
        (item) => item.n,
        (item) => item.liq,
      ).map((item) => item.id),
    ).toEqual(["b", "c", "a", "d"]);
  });

  it("no muta el arreglo original", () => {
    const items = [{ n: "3" }, { n: "1" }];

    ordenarPorNumeroRh(items, (item) => item.n);

    expect(items).toEqual([{ n: "3" }, { n: "1" }]);
  });

  it("devuelve el orden espejado cuando se pide invertido", () => {
    const items = [{ n: "1" }, { n: "2" }, { n: "3" }];

    expect(
      ordenarPorNumeroRh(items, (item) => item.n, undefined, {
        invertido: true,
      }),
    ).toEqual([{ n: "3" }, { n: "2" }, { n: "1" }]);
  });
});
