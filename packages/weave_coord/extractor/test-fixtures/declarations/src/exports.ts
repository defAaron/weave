const base: number = 10;
function helper(): number {
  return base;
}
const hiddenValue: string = "h";

export { helper as publicHelper };
export default base;
