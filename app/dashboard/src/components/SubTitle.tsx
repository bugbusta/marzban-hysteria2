import { Box, Text, Tooltip } from "@chakra-ui/react";
import { FC } from "react";

/** The name Happ shows for this user's subscription (own > group > global title), as a small chip under the username. */
export const SubTitle: FC<{ title?: string | null; max?: string }> = ({ title, max = "100%" }) => {
  const text = (title || "").replace(/\s+/g, " ").trim();
  if (!text) return null;
  return (
    <Tooltip label={text} placement="bottom-start" openDelay={400} hasArrow>
      <Box
        display="inline-flex"
        alignItems="center"
        maxW={max}
        mt="2px"
        px={2}
        borderRadius="full"
        bg="purple.50"
        color="purple.700"
        borderWidth="1px"
        borderColor="purple.100"
        _dark={{ bg: "whiteAlpha.100", color: "purple.200", borderColor: "whiteAlpha.200" }}
        lineHeight="18px"
      >
        <Text as="span" fontSize="11px" fontWeight="medium" isTruncated>
          {text}
        </Text>
      </Box>
    </Tooltip>
  );
};
