import { expect, test } from "vitest";
import { ordered } from "./app";

test("ordered sorts", () => expect(ordered(["b", "a"])).toEqual(["a", "b"]));
