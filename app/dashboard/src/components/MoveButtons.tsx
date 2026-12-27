import { HStack, IconButton } from "@chakra-ui/react";
import { ArrowDownIcon, ArrowUpIcon } from "@heroicons/react/24/outline";
import { FC } from "react";

/** Up/down buttons that move a whole group (an inbound or Hysteria2) on the Hosts screen; subscriptions follow that order. */
export const MoveButtons: FC<{
  onMove?: (dir: number) => void;
  canUp?: boolean;
  canDown?: boolean;
}> = ({ onMove, canUp, canDown }) => (
  <HStack spacing={0} flexShrink={0}>
    <IconButton
      aria-label="move up"
      size="xs"
      variant="ghost"
      isDisabled={!canUp}
      icon={<ArrowUpIcon width={16} />}
      onClick={() => onMove && onMove(-1)}
    />
    <IconButton
      aria-label="move down"
      size="xs"
      variant="ghost"
      isDisabled={!canDown}
      icon={<ArrowDownIcon width={16} />}
      onClick={() => onMove && onMove(1)}
    />
  </HStack>
);
