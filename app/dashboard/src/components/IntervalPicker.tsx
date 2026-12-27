import { Box, HStack, Text, useColorModeValue } from "@chakra-ui/react";
import { FC, useCallback, useEffect, useMemo, useRef } from "react";

const ITEM = 36; // px per row
const VISIBLE = 5; // rows shown (odd number: the middle one is the selected one)

/** One iOS-style wheel: scroll / swipe, it snaps to a row; tap a row to pick it. */
const Wheel: FC<{ values: number[]; value: number; onChange: (v: number) => void; label: string; pad?: boolean }> = ({
  values,
  value,
  onChange,
  label,
  pad,
}) => {
  const ref = useRef<HTMLDivElement>(null);
  const timer = useRef<any>(null);
  const programmatic = useRef(false);
  const idx = Math.max(0, values.indexOf(value));
  const hi = useColorModeValue("blackAlpha.100", "whiteAlpha.200");
  const fadeFrom = useColorModeValue("rgba(255,255,255,1)", "rgba(26,32,44,1)");
  const fadeTo = useColorModeValue("rgba(255,255,255,0)", "rgba(26,32,44,0)");

  const scrollToIdx = useCallback((i: number, smooth: boolean) => {
    const el = ref.current;
    if (!el) return;
    programmatic.current = true;
    el.scrollTo({ top: i * ITEM, behavior: smooth ? "smooth" : "auto" });
    setTimeout(() => (programmatic.current = false), smooth ? 350 : 60);
  }, []);

  // follow the value from outside (open / reset / typed elsewhere)
  useEffect(() => {
    const el = ref.current;
    if (el && Math.abs(el.scrollTop - idx * ITEM) > 2) scrollToIdx(idx, false);
  }, [idx, scrollToIdx]);

  const onScroll = () => {
    if (programmatic.current) return;
    clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      const el = ref.current;
      if (!el) return;
      const i = Math.min(values.length - 1, Math.max(0, Math.round(el.scrollTop / ITEM)));
      if (values[i] !== value) onChange(values[i]);
      scrollToIdx(i, true);
    }, 90);
  };

  useEffect(() => () => clearTimeout(timer.current), []);

  const padPx = ((VISIBLE - 1) / 2) * ITEM;
  return (
    <Box textAlign="center">
      <Text fontSize="xs" opacity={0.6} mb={1}>{label}</Text>
      <Box position="relative" w="76px" h={`${ITEM * VISIBLE}px`}>
        {/* selection band */}
        <Box position="absolute" left={0} right={0} top={`${padPx}px`} h={`${ITEM}px`} bg={hi} borderRadius="lg" pointerEvents="none" />
        <Box
          ref={ref}
          onScroll={onScroll}
          position="absolute"
          inset={0}
          overflowY="auto"
          sx={{
            scrollSnapType: "y mandatory",
            overscrollBehavior: "contain",
            touchAction: "pan-y",
            scrollbarWidth: "none",
            "&::-webkit-scrollbar": { display: "none" },
          }}
          py={`${padPx}px`}
          role="listbox"
          aria-label={label}
          tabIndex={0}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown" && idx < values.length - 1) { e.preventDefault(); onChange(values[idx + 1]); }
            if (e.key === "ArrowUp" && idx > 0) { e.preventDefault(); onChange(values[idx - 1]); }
          }}
        >
          {values.map((v, i) => (
            <Box
              key={v}
              h={`${ITEM}px`}
              display="flex"
              alignItems="center"
              justifyContent="center"
              cursor="pointer"
              sx={{ scrollSnapAlign: "center" }}
              fontSize={i === idx ? "xl" : "md"}
              fontWeight={i === idx ? "bold" : "normal"}
              opacity={i === idx ? 1 : Math.max(0.2, 0.55 - Math.abs(i - idx) * 0.15)}
              style={{ fontVariantNumeric: "tabular-nums" }}
              role="option"
              aria-selected={i === idx}
              onClick={() => { onChange(v); scrollToIdx(i, true); }}
            >
              {pad ? String(v).padStart(2, "0") : v}
            </Box>
          ))}
        </Box>
        {/* top / bottom fade */}
        <Box position="absolute" left={0} right={0} top={0} h={`${ITEM * 1.4}px`} pointerEvents="none"
          bgGradient={`linear(to-b, ${fadeFrom}, ${fadeTo})`} />
        <Box position="absolute" left={0} right={0} bottom={0} h={`${ITEM * 1.4}px`} pointerEvents="none"
          bgGradient={`linear(to-t, ${fadeFrom}, ${fadeTo})`} />
      </Box>
    </Box>
  );
};

/** Auto-update interval as hours + minutes wheels. `value` and `onChange` are in HOURS (may be fractional: 1.5 = 1 h 30 min). */
export const IntervalPicker: FC<{
  value: number;
  onChange: (hours: number) => void;
  hoursLabel?: string;
  minutesLabel?: string;
  max?: number;
}> = ({ value, onChange, hoursLabel = "hours", minutesLabel = "min", max = 744 }) => {
  const total = Math.max(0, Math.round((Number(value) || 0) * 60));
  const h = Math.min(max, Math.floor(total / 60));
  const m = total % 60;
  const hours = useMemo(() => Array.from({ length: max + 1 }, (_, i) => i), [max]);
  const minutes = useMemo(() => Array.from({ length: 60 }, (_, i) => i), []);
  const emit = (hh: number, mm: number) => {
    let t = hh * 60 + mm;
    if (t < 1) t = 1; // 0 would mean "hide"; the dropdown above has its own Hide
    onChange(Math.round((t / 60) * 10000) / 10000);
  };
  return (
    <HStack spacing={1} justify="center" align="end">
      <Wheel values={hours} value={h} onChange={(v) => emit(v, m)} label={hoursLabel} />
      <Text fontSize="2xl" fontWeight="bold" pb="86px">:</Text>
      <Wheel values={minutes} value={m} onChange={(v) => emit(h, v)} label={minutesLabel} pad />
    </HStack>
  );
};
