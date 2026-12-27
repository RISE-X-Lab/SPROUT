import { sortBy } from "lodash-es";

export const ordered = (names: string[]) => sortBy(names);
export const App = () => <ul>{ordered(["b", "a"]).map((n) => <li key={n}>{n}</li>)}</ul>;
