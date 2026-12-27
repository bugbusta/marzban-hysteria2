import { Badge } from "@chakra-ui/react";
import { FC } from "react";
import { User } from "types/User";

/** Name of the user's group next to the status (nothing for users without a group). */
export const GroupBadge: FC<{ user: User }> = ({ user }) =>
  user.group_name ? (
    <Badge
      data-testid="group-badge"
      colorScheme="blue"
      variant="subtle"
      fontSize="xs"
      px={2}
      borderRadius="full"
      whiteSpace="nowrap"
      maxW="140px"
      overflow="hidden"
      textOverflow="ellipsis"
      textTransform="none"
    >
      {user.group_name}
    </Badge>
  ) : null;
