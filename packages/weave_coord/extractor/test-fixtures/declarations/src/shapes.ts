export type ID = string | number;

export interface Shape {
  id: ID;
  area(): number;
}

interface Hidden {
  secret: string;
}

export enum Color {
  Red,
  Green = 5,
}

export const PI_APPROX: number = 3;
let counter: number = 0;
export const { width, label } = { width: 2, label: "w" };

export function area(shape: Shape): number {
  const scale = 2;
  function inner(): number {
    return scale * PI_APPROX;
  }
  counter += 1;
  return shape.area() * inner();
}

export const double = (n: number): number => n * 2;

export namespace Geo {
  export const ORIGIN: number = 0;
  const hidden: number = 1;
  export function dist(): number {
    return hidden + ORIGIN;
  }
}

namespace Internal {
  export const flag: boolean = true;
}

export function pick(c: Color): boolean {
  return c === Color.Red && Internal.flag && Math.max(1, 2) > 0;
}

export type Holder = typeof counter;

export function useHidden(h: Hidden): string {
  return h.secret;
}
