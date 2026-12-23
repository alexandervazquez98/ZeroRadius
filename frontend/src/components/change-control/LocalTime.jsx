import dayjs from 'dayjs';
import utc from 'dayjs/plugin/utc';
import { utcTime } from '../../utils/backupFormat';

dayjs.extend(utc);

/** A UTC date from the API in local time; UTC on hover. */
export default function LocalTime({ value }) {
    return <span title={utcTime(value)} className="whitespace-nowrap">{dayjs.utc(value).local().format('YYYY-MM-DD HH:mm')}</span>;
}
