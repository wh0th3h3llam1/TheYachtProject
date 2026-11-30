import { useEffect } from "react"
import { AlarmBand } from "@/components/alarm-band"
import { AskSheet } from "@/components/ask-sheet"
import { BridgeView, CamerasView } from "@/components/views"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Kbd } from "@/components/ui/kbd"
import {
  Sidebar, SidebarContent, SidebarGroup, SidebarGroupContent, SidebarGroupLabel, SidebarHeader, SidebarInset,
  SidebarMenu, SidebarMenuBadge, SidebarMenuButton, SidebarMenuItem, SidebarProvider, SidebarTrigger,
} from "@/components/ui/sidebar"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Toaster } from "@/components/ui/sonner"
import { TooltipProvider } from "@/components/ui/tooltip"
import { loadCameras, loadTrack } from "@/lib/api"
import { unlockAudio, useDetectionLoop } from "@/lib/engine"
import { useTwin } from "@/store"

export default function App() {
  const view = useTwin((s) => s.view)
  const setView = useTwin((s) => s.setView)
  const layout = useTwin((s) => s.layout)
  const setLayout = useTwin((s) => s.setLayout)
  const incidents = useTwin((s) => s.incidents)
  const online = useTwin((s) => s.online)
  const setAsk = useTwin((s) => s.setAsk)

  useEffect(() => {
    void loadCameras().then(async ({ cameras, online }) => {
      useTwin.getState().setCameras(cameras, online)
      for (const c of cameras) useTwin.getState().setTrack(c.id, await loadTrack(c.track_url))
    })
    const onKey = (e: KeyboardEvent) => {
      const typing = /input|textarea/i.test((e.target as HTMLElement).tagName)
      if (e.key === "/" && !typing) { e.preventDefault(); setAsk(true) }
    }
    const unlock = () => unlockAudio()
    window.addEventListener("keydown", onKey)
    window.addEventListener("pointerdown", unlock, { once: true })
    return () => { window.removeEventListener("keydown", onKey); window.removeEventListener("pointerdown", unlock) }
  }, [setAsk])

  useDetectionLoop()

  return (
    <TooltipProvider>
      <SidebarProvider>
        <Sidebar>
          <SidebarHeader>
            <div className="flex items-center gap-2 px-2 py-1.5 font-semibold">
              <span className="size-5 rounded-md bg-[conic-gradient(from_200deg,var(--color-primary),#ffd38a,var(--color-primary))]" />Eris twin
            </div>
          </SidebarHeader>
          <SidebarContent>
            <SidebarGroup>
              <SidebarGroupLabel>Vessel</SidebarGroupLabel>
              <SidebarGroupContent>
                <SidebarMenu>
                  <SidebarMenuItem><SidebarMenuButton isActive={view === "bridge"} onClick={() => setView("bridge")}>Bridge</SidebarMenuButton></SidebarMenuItem>
                  <SidebarMenuItem>
                    <SidebarMenuButton isActive={view === "cameras"} onClick={() => setView("cameras")}>Cameras</SidebarMenuButton>
                    {incidents.length > 0 && <SidebarMenuBadge className="bg-destructive text-white">{incidents.length}</SidebarMenuBadge>}
                  </SidebarMenuItem>
                </SidebarMenu>
              </SidebarGroupContent>
            </SidebarGroup>
            <SidebarGroup>
              <SidebarGroupLabel>Coming later</SidebarGroupLabel>
              <SidebarGroupContent>
                <SidebarMenu>
                  {["Alarms", "Replay", "Maintenance", "Fleet"].map((n) => (
                    <SidebarMenuItem key={n}><SidebarMenuButton disabled className="opacity-50">{n}</SidebarMenuButton></SidebarMenuItem>
                  ))}
                </SidebarMenu>
              </SidebarGroupContent>
            </SidebarGroup>
          </SidebarContent>
        </Sidebar>
        <SidebarInset className="min-w-0">
          <AlarmBand />
          <header className="flex h-14 items-center justify-between gap-3 border-b px-4">
            <div className="flex items-center gap-3">
              <SidebarTrigger />
              <span className="text-sm text-muted-foreground">Eris / <span className="text-foreground">{view === "bridge" ? "Bridge" : "Cameras"}</span></span>
            </div>
            <div className="flex items-center gap-2">
              {view === "cameras" && (
                <Tabs value={layout} onValueChange={(v) => setLayout(v as "single" | "grid")}>
                  <TabsList><TabsTrigger value="single">Single</TabsTrigger><TabsTrigger value="grid">Grid</TabsTrigger></TabsList>
                </Tabs>
              )}
              <Badge variant={incidents.length ? "destructive" : "outline"}>{incidents.length ? `${incidents.length} alarm${incidents.length > 1 ? "s" : ""}` : online ? "All clear" : "All clear, demo mode"}</Badge>
              <Button onClick={() => setAsk(true)}>Ask the twin <Kbd className="ml-1 bg-primary-foreground/15 text-primary-foreground">/</Kbd></Button>
            </div>
          </header>
          <main className="min-w-0">{view === "bridge" ? <BridgeView /> : <CamerasView />}</main>
        </SidebarInset>
      </SidebarProvider>
      <AskSheet />
      <Toaster theme="dark" position="bottom-right" richColors closeButton visibleToasts={3} />
    </TooltipProvider>
  )
}
