import { Navigate, Route, Routes } from "react-router-dom"

import { AppShell } from "@/components/layout/app-shell"
import { NotFoundRoute } from "@/routes/not-found"
import {
  RoomCluesRoute,
  RoomHostRoute,
  RoomIndexRoute,
  RoomNotesRoute,
  RoomRoute,
  RoomSavesRoute,
} from "@/routes/room"
import { RoomRelationsRoute } from "@/routes/room-relations"
import { RoomsListRoute } from "@/routes/rooms-list"
import { SessionCluesRoute } from "@/routes/session-clues"
import { SessionDiscussRoute } from "@/routes/session-discuss"
import { SessionHostRoute } from "@/routes/session-host"
import { SessionNotesRoute } from "@/routes/session-notes"
import { SessionRelationsRoute } from "@/routes/session-relations"
import { SessionSavesRoute } from "@/routes/session-saves"
import { SessionStartRoute } from "@/routes/session-start"
import { SessionsListRoute } from "@/routes/sessions-list"
import { SettingsRoute } from "@/routes/settings"
import { ScriptsRoute } from "@/routes/scripts"
import { StatsRoute } from "@/routes/stats"

export function App() {
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route index element={<Navigate to="/dashboard" replace />} />
        <Route path="dashboard" element={<ScriptsRoute />} />
        <Route path="scripts" element={<Navigate to="/dashboard" replace />} />
        <Route path="rooms" element={<RoomsListRoute />} />
        <Route path="rooms/:roomId" element={<RoomRoute />}>
          <Route index element={<RoomIndexRoute />} />
          <Route path="host" element={<RoomHostRoute />} />
          <Route path="clues" element={<RoomCluesRoute />} />
          <Route path="clues/:act" element={<RoomCluesRoute />} />
          <Route path="relations" element={<RoomRelationsRoute />} />
          <Route path="notes" element={<RoomNotesRoute />} />
          <Route path="saves" element={<RoomSavesRoute />} />
        </Route>
        <Route path="sessions" element={<SessionsListRoute />} />
        <Route path="sessions/:sid/start" element={<SessionStartRoute />} />
        <Route path="sessions/:sid/host" element={<SessionHostRoute />} />
        <Route path="sessions/:sid/discuss" element={<SessionDiscussRoute />} />
        <Route path="sessions/:sid/clues" element={<SessionCluesRoute />} />
        <Route path="sessions/:sid/clues/:act" element={<SessionCluesRoute />} />
        <Route path="sessions/:sid/relations" element={<SessionRelationsRoute />} />
        <Route path="sessions/:sid/notes" element={<SessionNotesRoute />} />
        <Route path="sessions/:sid/saves" element={<SessionSavesRoute />} />
        <Route path="settings" element={<SettingsRoute />} />
        <Route path="stats" element={<StatsRoute />} />
        <Route path="*" element={<NotFoundRoute />} />
      </Route>
    </Routes>
  )
}
