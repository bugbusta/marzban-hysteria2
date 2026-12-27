import { BoxProps, HStack, Link, Text } from "@chakra-ui/react";
import { FC } from "react";

export const Footer: FC<BoxProps> = (props) => (
  <HStack w="full" py="0" position="relative" {...props}>
    <Text display="inline-block" flexGrow={1} textAlign="center" color="gray.500" fontSize="xs">
      by xd ·{" "}
      <Link color="blue.400" href="https://t.me/yone_xd" isExternal>
        @yone_xd
      </Link>{" "}
      &amp;{" "}
      bugbusta ·{" "}
      <Link color="blue.400" href="https://t.me/art_servers" isExternal>
        @art_servers
      </Link>
    </Text>
  </HStack>
);
