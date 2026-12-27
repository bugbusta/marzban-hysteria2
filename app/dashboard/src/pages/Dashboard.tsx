import { Box, VStack } from "@chakra-ui/react";
import { DeleteUserModal } from "components/DeleteUserModal";
import { Filters } from "components/Filters";
import { Footer } from "components/Footer";
import { Header } from "components/Header";
import { SelectionBar } from "components/SelectionBar";
import { ResetAllUsageModal } from "components/ResetAllUsageModal";
import { ResetUserUsageModal } from "components/ResetUserUsageModal";
import { RevokeSubscriptionModal } from "components/RevokeSubscriptionModal";
import { UsersTable } from "components/UsersTable";
import { fetchInbounds, useDashboard } from "contexts/DashboardContext";
import { lazyDialog } from "utils/lazyDialog";
import { useSelection } from "utils/selection";
import { FC, useEffect } from "react";
import { Statistics } from "../components/Statistics";

const CoreSettingsModal = lazyDialog((s) => s.isEditingCore, () => import("components/CoreSettingsModal").then((m) => ({ default: m.CoreSettingsModal })));
const HostsDialog = lazyDialog((s) => s.isEditingHosts, () => import("components/HostsDialog").then((m) => ({ default: m.HostsDialog })));
const SystemDialog = lazyDialog((s) => s.isEditingSystem, () => import("components/SystemDialog").then((m) => ({ default: m.SystemDialog })));
const DeviceLimitDialog = lazyDialog((s) => s.isEditingDeviceLimit, () => import("components/DeviceLimitDialog").then((m) => ({ default: m.DeviceLimitDialog })));
const GoogleApiDialog = lazyDialog((s) => s.isEditingGoogleApi, () => import("components/google/GoogleApiDialog").then((m) => ({ default: m.GoogleApiDialog })));
const GroupsDialog = lazyDialog((s) => s.isEditingGroups, () => import("components/GroupsDialog").then((m) => ({ default: m.GroupsDialog })));
const Hysteria2Dialog = lazyDialog((s) => s.isEditingHysteria2, () => import("components/Hysteria2Dialog").then((m) => ({ default: m.Hysteria2Dialog })));
const NodesDialog = lazyDialog((s) => s.isEditingNodes, () => import("components/NodesModal").then((m) => ({ default: m.NodesDialog })));
const NodesUsage = lazyDialog((s) => s.isShowingNodesUsage, () => import("components/NodesUsage").then((m) => ({ default: m.NodesUsage })));
const QRCodeDialog = lazyDialog((s) => s.QRcodeLinks !== null, () => import("components/QRCodeDialog").then((m) => ({ default: m.QRCodeDialog })));
const UserDialog = lazyDialog((s) => s.isCreatingNewUser || !!s.editingUser, () => import("components/UserDialog").then((m) => ({ default: m.UserDialog })));

export const Dashboard: FC = () => {
  const hasSelection = useSelection((s) => s.selected.length > 0 || s.allMatching);
  useEffect(() => {
    useDashboard.getState().refetchUsers();
    fetchInbounds();
  }, []);
  return (
    <VStack justifyContent="space-between" minH="100vh" p="6" rowGap={4}>
      <Box w="full">
        <Header />
        <Statistics mt="4" />
        <Filters />
        <UsersTable />
        <UserDialog />
        <DeleteUserModal />
        <QRCodeDialog />
        <HostsDialog />
        <ResetUserUsageModal />
        <RevokeSubscriptionModal />
        <NodesDialog />
        <Hysteria2Dialog />
        <DeviceLimitDialog />
        <GoogleApiDialog />
        <GroupsDialog />
        <SelectionBar />
        <SystemDialog />
        <NodesUsage />
        <ResetAllUsageModal />
        <CoreSettingsModal />
      </Box>
      <Footer />
      <Box h={hasSelection ? "84px" : 0} />
    </VStack>
  );
};

export default Dashboard;
