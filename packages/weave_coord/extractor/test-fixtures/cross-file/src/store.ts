import type { User } from "./models";

export class Store {
  users: User[] = [];

  find(id: number): User | undefined {
    return this.users.find((u) => u.id === id);
  }
}

export function createStore(): Store {
  return new Store();
}
