<script setup lang="ts">
import AnswerLine from '../components/AnswerLine.vue'
import { useAnswer } from '../composables/useAnswer'
import { comingNext } from '../lib/comingNext'
import { useControllable } from '../composables/useControllable'
import type { Charger } from '../api'
import type { LiveDevice } from '../composables/useLiveDevices'
import type { DeviceRow } from '../composables/useDeviceRows'
import type { DeviceNowRow } from '../lib/deviceNow'
import { computed } from 'vue'
import DeviceGroupCard from '../components/devices/DeviceGroupCard.vue'
import DeviceNow from '../components/devices/DeviceNow.vue'
import { useCarRows } from '../composables/useCarRows'
import { useCars } from '../composables/useCars'
import { useDeviceEnergy } from '../composables/useDeviceEnergy'
import { scaleOf, useDeviceRows } from '../composables/useDeviceRows'
import { chargerNow, factBadges, withFacts } from '../lib/deviceNow'
import { energyLine } from '../lib/energy'
import { PURPOSE_ICONS, PURPOSE_ORDER, PURPOSE_TITLES } from '../lib/purposes'
import { injectStatus } from '../composables/useStatus'
import { navItem } from '../nav'

// Every device of the house by what it is for, each as the row Home shows
// (Home shows a selection, this page all of them); a row opens the device's
// page.  Badges add what the row on Home leaves out: a device that does not
// answer, one Nornwatt only observes, one switched through another device,
// calculated or without a meter of its own.  A car says where it is plugged
// in; the chargers no car of the house is plugged in at follow the cars.
const status = injectStatus()
const { cars, chargers, controllable } = useCars()
const { live, rowsOf } = useDeviceRows(status, controllable)
const { carRows, guest } = useCarRows(status, cars, chargers, controllable)
// What each device did since midnight; a car's charging is measured at its charger.
const { today } = useDeviceEnergy()

interface Item { key: string, row: DeviceNowRow, to: string, today: string | null }

/** The group pages (the menu's item: its link and name); Solar and Meters have none. */
const GROUP_PAGES: Record<string, string> = {
  storage: 'batteries', mobility: 'cars', heating_cooling: 'heating', appliance: 'appliances',
}

// Any device, also a switch that is part of another (not a row of its own).
const labelOf = (id: string) => (status.value?.devices ?? []).find(d => d.device_id === id)?.label ?? id
const boxOf = (id: string) => chargers.value.find(c => c.charger_id === id)
/** A charger without a car answers nothing: that is not a fault. */
const resting = (d: LiveDevice) => d.category === 'charger' && boxOf(d.device_id)?.plugged === false
const facts = (d: LiveDevice) => factBadges(d, { resting: resting(d), labelOf })
const item = (r: DeviceRow, row: DeviceNowRow = r.row): Item => ({
  key: r.device.device_id, row: withFacts(row, facts(r.device)), to: r.to,
  today: energyLine(r.device.category, today.value[r.device.device_id]),
})

/** Cars (as on Home), the guest car while it is plugged in, then the
 *  chargers no car of the house is plugged in at. */
const mobility = computed<Item[]>(() => {
  const house = new Set(cars.value.map(c => c.vehicle_id))
  const atCar = (c: Charger | undefined) => !!c?.plugged && !c.session?.guest && house.has(c.session?.vehicle_id ?? '')
  const carItems = carRows.value.map((c): Item => {
    const id = c.ev.vehicle_id
    const d = live.value.find(x => x.device_id === id)
    const box = chargers.value.find(x => x.plugged && !x.session?.guest && x.session?.vehicle_id === id)
      ?? chargers.value.find(x => x.default_vehicle === id)
    return {
      key: id, row: d ? withFacts(c.row, facts(d)) : c.row, to: c.to,
      today: box ? energyLine('vehicle', today.value[box.charger_id]) : null,
    }
  })
  const guestItems: Item[] = guest.value?.plugged ? [{ key: 'guest', row: guest.value.row, to: '/cars', today: null }] : []
  const rest = rowsOf('mobility').filter(r => r.device.category !== 'vehicle')
    .filter(r => !(r.device.category === 'charger' && atCar(boxOf(r.device.device_id))))
    .map(r => (r.device.category === 'charger' ? item(r, chargerNow(r.device, boxOf(r.device.device_id))) : item(r)))
  return [...carItems, ...guestItems, ...rest]
})

const groups = computed(() => PURPOSE_ORDER
  .map(p => ({
    id: p, title: PURPOSE_TITLES[p], icon: PURPOSE_ICONS[p],
    to: navItem(GROUP_PAGES[p] ?? '')?.to ?? null, link: navItem(GROUP_PAGES[p] ?? '')?.title ?? null,
    items: p === 'mobility' ? mobility.value : rowsOf(p).map(r => item(r)),
  }))
  .map(g => ({ ...g, scale: g.id === 'mobility' ? 11000 : scaleOf(g.items) }))
  .filter(g => g.items.length))
// In short: what the plan changes next across every device.
const { loaded: planLoaded, now: planNow } = useControllable()
const answer = useAnswer(() => ({
  devices: status.value?.configuration?.devices ?? 1,
  next: comingNext(controllable.value, planNow.value, 24, 1).items[0] ?? null,
  loaded: planLoaded.value, now: planNow.value,
}))
</script>

<template>
  <div>
    <AnswerLine v-if="groups.length" :answer="answer" />
    <div v-if="groups.length" class="group-tiles devices-cards" data-testid="devices-groups">
      <DeviceGroupCard
        v-for="g in groups" :key="g.id" :title="g.title" :icon="g.icon" :to="g.to" :link-text="g.link"
        :data-testid="'devices-' + g.id"
      >
        <DeviceNow v-for="i in g.items" :key="i.key" :row="i.row" :to="i.to" :scale-w="g.scale" :today="i.today" />
      </DeviceGroupCard>
    </div>
    <div v-else class="text-muted-foreground py-4 text-sm">{{ status ? $t('devices.all.none') : $t('devices.loading') }}</div>
  </div>
</template>

<style scoped>
.devices-cards { align-items: start; }
</style>
