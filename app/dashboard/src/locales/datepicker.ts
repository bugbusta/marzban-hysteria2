import "react-datepicker/dist/react-datepicker.css";
import fa from "date-fns/locale/fa-IR";
import ru from "date-fns/locale/ru";
import tr from "date-fns/locale/tr";
import zh from "date-fns/locale/zh-CN";
import { registerLocale } from "react-datepicker";

registerLocale("zh-cn", zh);
registerLocale("ru", ru);
registerLocale("fa", fa);
registerLocale("tr", tr);
