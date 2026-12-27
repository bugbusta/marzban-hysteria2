import { create } from "zustand";

type SelectionState = {
  selected: string[];
  allMatching: boolean; // "all N users matching the current filter", not only the visible page
  toggle: (name: string) => void;
  setMany: (names: string[], on: boolean) => void;
  setAllMatching: (v: boolean) => void;
  clear: () => void;
};

export const useSelection = create<SelectionState>((set, get) => ({
  selected: [],
  allMatching: false,
  toggle: (name) => {
    const cur = get().selected;
    set({
      allMatching: false,
      selected: cur.includes(name) ? cur.filter((x) => x !== name) : [...cur, name],
    });
  },
  setMany: (names, on) => {
    const cur = new Set(get().selected);
    names.forEach((n) => (on ? cur.add(n) : cur.delete(n)));
    set({ selected: Array.from(cur), allMatching: false });
  },
  setAllMatching: (v) => set({ allMatching: v }),
  clear: () => set({ selected: [], allMatching: false }),
}));
