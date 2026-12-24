// The reusable field editors of the configuration UI.
//
//   ScalarInput        text / number / yes-no / choice
//   OptionSelect       dropdown over { value, label }
//   Combobox           text field with a searchable suggestion list
//   EntityPicker       Home Assistant entity, searchable by name, id and area
//   EntityValueInput   an option or attribute of an entity chosen elsewhere
//   NotifyTargetPicker a notification service of Home Assistant (push target)
//   SwatchPicker       a colour of the palette (a group's or a device's)
//   TradeMarginEditor  what a battery trade must earn: named levels or an own value
//   HolidayPlaceEditor a person's public holidays: country and region by name
//   SearchPicker       one of many choices found by typing (time zone, currency)
//   SecretPicker       reference to (and creation of) a secret in secrets.yaml
//   ListEditor         ordered list of simple values
//   TableEditor        list of records, one column per field
//   MapEditor          mapping with free keys
//   JsonEditor         raw fallback
//   LoadProfileEditor  static load profile per day type
//   PluginEditor       type + that plugin's settings (tariff, forecast)
//   LearningEditor     on / off / on with options
//   WeekdaysEditor     weekdays of a time window (Mo … Su toggles)
//   TimeInput          time on a quarter hour (hour + minute dropdowns)
//   MonthDayInput      day of the year, MM-DD (day + month dropdowns)
//   CardListEditor     list of records with nested lists, one card per record
//   TouPeriodsEditor   periods of a time-of-use tariff + the resulting week
//   FieldInput         picks the editor for a spec
//   SchemaField        label + FieldInput + hint
//   SchemaForm         grid of SchemaFields for a mapping
//
// They nest in each other (a form holds a table whose cells are fields …), so
// they are registered globally instead of importing one another.
import type { App, Component } from 'vue'
import ScalarInput from './ScalarInput.vue'
import OptionSelect from './OptionSelect.vue'
import Combobox from './Combobox.vue'
import EntityPicker from './EntityPicker.vue'
import EntityValueInput from './EntityValueInput.vue'
import NotifyTargetPicker from './NotifyTargetPicker.vue'
import SwatchPicker from './SwatchPicker.vue'
import TradeMarginEditor from './TradeMarginEditor.vue'
import HolidayPlaceEditor from './HolidayPlaceEditor.vue'
import SearchPicker from './SearchPicker.vue'
import SecretPicker from './SecretPicker.vue'
import ListEditor from './ListEditor.vue'
import TableEditor from './TableEditor.vue'
import MapEditor from './MapEditor.vue'
import JsonEditor from './JsonEditor.vue'
import LoadProfileEditor from './LoadProfileEditor.vue'
import PluginEditor from './PluginEditor.vue'
import LearningEditor from './LearningEditor.vue'
import WeekdaysEditor from './WeekdaysEditor.vue'
import TimeInput from './TimeInput.vue'
import MonthDayInput from './MonthDayInput.vue'
import CardListEditor from './CardListEditor.vue'
import TouPeriodsEditor from './TouPeriodsEditor.vue'
import FieldInput from './FieldInput.vue'
import SchemaField from './SchemaField.vue'
import SchemaForm from './SchemaForm.vue'

const COMPONENTS: Record<string, Component> = {
  ScalarInput, OptionSelect, Combobox, EntityPicker, EntityValueInput, NotifyTargetPicker, SwatchPicker, TradeMarginEditor, HolidayPlaceEditor, SearchPicker, SecretPicker, ListEditor, TableEditor, MapEditor,
  JsonEditor, LoadProfileEditor, PluginEditor, LearningEditor, WeekdaysEditor, TimeInput, MonthDayInput, CardListEditor,
  TouPeriodsEditor, FieldInput, SchemaField, SchemaForm,
}

export function registerFieldComponents(app: App): void {
  for (const [name, component] of Object.entries(COMPONENTS)) app.component(name, component)
}
