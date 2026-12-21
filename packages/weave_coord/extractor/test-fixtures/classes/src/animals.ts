import { logged, sealed } from "./decorators";

export interface Named {
  name: string;
}

export interface Speaker extends Named {
  speak(): string;
}

export class Animal {
  constructor(public readonly name: string) {}

  describe(): string {
    return this.name;
  }
}

@sealed
export class Dog extends Animal implements Speaker {
  private tricks: number = 0;
  #secret: string = "bone";
  protected owner: string = "";
  static count: number = 0;

  constructor(name: string) {
    super(name);
    Dog.count += 1;
  }

  @logged
  speak(): string {
    this.tricks += 1;
    return this.#secret + this.describe();
  }
}

export class Plain {
  value: number = 1;
}

export function makePlain(): Plain {
  return new Plain();
}

class Local {
  run(): void {}
}

export function make(): Speaker {
  new Local().run();
  return new Dog("rex");
}
