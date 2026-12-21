export function format(value: string): string;
export function format(value: number): string;
export function format(value: string | number): string {
  return String(value);
}

export interface Box {
  width: number;
}

export interface Box {
  height: number;
}

export function greet(): string {
  return "hello";
}

export namespace greet {
  export const prefix: string = "hi";
}

export const greeting: string = greet.prefix + greet();

export class Counter {
  add(n: number): void;
  add(n: string): void;
  add(n: number | string): void {}
}
