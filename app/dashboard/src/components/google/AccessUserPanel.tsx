import { Box } from "@chakra-ui/react";
import { FC, MutableRefObject } from "react";
import { AccessPolicyEditor, PolicyDraft } from "./AccessPolicyEditor";

/** Shown in the user dialog right under the expiry date (calendar): the user's own timer + schedule. Works for a new user
 *  too (empty username): the pending policy is applied together with the user when the dialog's Save is pressed. */
export const AccessUserPanel: FC<{ username?: string; draft?: MutableRefObject<PolicyDraft | null> }> = ({ username, draft }) => (
  <Box mb="10px"><AccessPolicyEditor scope="user" id={username || ""} draft={draft} compact /></Box>
);
