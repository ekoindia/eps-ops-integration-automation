import { Navigate, Route, Routes } from "react-router-dom";

import { AppShell } from "@/shell/AppShell";
import { useSession } from "@/shell/session";
import { AboutScreen } from "@/screens/AboutScreen";
import { ActivityScreen } from "@/screens/ActivityScreen";
import { ProvisioningScreen } from "@/screens/ProvisioningScreen";
import { DecisionLogScreen } from "@/screens/DecisionLogScreen";
import { EndpointsScreen } from "@/screens/EndpointsScreen";
import { RepliesScreen } from "@/screens/RepliesScreen";
import { QueueScreen } from "@/screens/QueueScreen";
import { TopicsScreen } from "@/screens/TopicsScreen";
import { KitchenSinkScreen } from "@/screens/KitchenSinkScreen";
import { LogChecksScreen } from "@/screens/LogChecksScreen";
import { NotFoundScreen } from "@/screens/NotFoundScreen";
import { OperationsScreen } from "@/screens/OperationsScreen";
import { RequestDetailScreen } from "@/screens/RequestDetailScreen";
import { RequestsScreen } from "@/screens/RequestsScreen";
import { LoginScreen } from "@/screens/LoginScreen";
import { SettingsScreen } from "@/screens/SettingsScreen";

export function App() {
  const session = useSession();

  // `unknown` means /health has not answered yet. Rendering nothing for those few
  // milliseconds beats flashing a password prompt at somebody who is already signed in.
  if (session.status === "unknown") return null;
  if (session.status === "anonymous") return <LoginScreen />;

  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route path="/" element={<OperationsScreen />} />
        <Route path="/provisioning" element={<ProvisioningScreen />} />
        <Route path="/requests" element={<RequestsScreen />} />
        <Route path="/requests/:cspCode" element={<RequestDetailScreen />} />
        <Route path="/queue" element={<QueueScreen />} />
        <Route path="/attention" element={<Navigate to="/queue?tab=credentials" replace />} />
        <Route path="/activity" element={<ActivityScreen />} />
        {/* The Support assistant read a corpus API belonging to reply2, a repo that is
            not checked out here — nothing in this tree could start it. Removed
            2026-09-18. A bookmark should land somewhere honest rather than on the 404. */}
        <Route path="/support" element={<Navigate to="/" replace />} />
        {/* Same shape for the diagnosis service: the routes stay mounted even when
            reply3 is absent, because each screen explains its own backend's absence
            better than a 404 would. What the shell hides is the rail icon. */}
        <Route path="/replies" element={<RepliesScreen />} />
        <Route path="/replies/topics" element={<TopicsScreen />} />
        <Route path="/replies/log" element={<DecisionLogScreen />} />
        <Route path="/replies/waiting" element={<Navigate to="/queue?tab=replies" replace />} />
        <Route path="/replies/logs" element={<LogChecksScreen />} />
        {/* One 700-line screen until 2026-09-18, split into the three above. */}
        <Route path="/diagnosis" element={<Navigate to="/replies" replace />} />
        <Route path="/endpoints" element={<EndpointsScreen />} />
        <Route path="/about" element={<AboutScreen />} />
        <Route path="/settings" element={<SettingsScreen />} />
        <Route path="/dev/kitchen-sink" element={<KitchenSinkScreen />} />
        <Route path="/index.html" element={<Navigate to="/" replace />} />
        <Route path="*" element={<NotFoundScreen />} />
      </Route>
    </Routes>
  );
}
