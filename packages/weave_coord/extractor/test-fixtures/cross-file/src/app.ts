import { createStore } from "./store";
import { helper } from "extpkg";
import { ghost } from "./ghost";
import data from "./data.json";
export * from "./models";

export type Admin = import("./models").Role;

export function run(): number {
  const store = createStore();
  const user = store.find(helper(1));
  void import("./lazy");
  return (user?.id ?? 0) + ghost + data.count;
}
