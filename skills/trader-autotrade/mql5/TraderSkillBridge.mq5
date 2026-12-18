//+------------------------------------------------------------------+
//|                                            TraderSkillBridge.mq5 |
//|                        Trader Skill ID - MT5 Demo File Bridge EA |
//|                        Follows skills/trader-autotrade/PROTOCOL.md|
//+------------------------------------------------------------------+
#property copyright "Trader Skill ID (MIT)"
#property version   "1.01"
#property strict
#define EA_VERSION  "1.01"

#include <Trade\Trade.mqh>

//--- EA Inputs (no input can disable demo-only mode)
input string AllowedSymbols = "EURUSD,GBPUSD,USDJPY"; // Comma-separated pack symbols
input string SymbolSuffix   = "";                     // Broker symbol suffix (e.g. "m")
input double MaxVolume      = 0.10;                   // Hard max lot size per order
input int    MaxPositions   = 1;                      // Max concurrent positions for MagicNumber
input double DailyLossLimit = 100.0;                  // Daily loss limit in account currency (0=off)
input string FlatTimeUTC    = "21:45";                // 21:45 UTC winter (EST), 20:45 UTC summer (EDT)
input long   MagicNumber    = 20261217;               // Unique magic number for this EA
input string BridgeFolder   = "TraderSkillID";        // Subfolder under FILE_COMMON

CTrade g_trade;
string g_symbols[];
string g_processed_ids[];
string g_logged_deals[];
int    g_flat_minutes = -1;
int    g_last_flat_day = -1;
int    g_loss_halted_day = -1;
datetime g_last_find_err_log = 0;

//+------------------------------------------------------------------+
//| Demo-only guard: cannot be bypassed by any input                 |
//+------------------------------------------------------------------+
bool IsDemoAccount()
  {
   return (AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_DEMO);
  }

string TradeModeString()
  {
   long mode = AccountInfoInteger(ACCOUNT_TRADE_MODE);
   if(mode == ACCOUNT_TRADE_MODE_DEMO)    return "demo";
   if(mode == ACCOUNT_TRADE_MODE_CONTEST) return "contest";
   return "real";
  }

//+------------------------------------------------------------------+
//| Time helpers (UTC ISO: YYYY-MM-DDTHH:MM:SSZ)                     |
//+------------------------------------------------------------------+
string FormatUtcIso(datetime ts)
  {
   MqlDateTime dt;
   TimeToStruct(ts, dt);
   return StringFormat("%04d-%02d-%02dT%02d:%02d:%02dZ",
                       dt.year, dt.mon, dt.day, dt.hour, dt.min, dt.sec);
  }

datetime ParseUtcIso(string s)
  {
   StringTrimLeft(s);
   StringTrimRight(s);
   if(StringLen(s) < 19) return 0;
   string date_part = StringSubstr(s, 0, 10);
   string time_part = StringSubstr(s, 11, 8);
   StringReplace(date_part, "-", ".");
   return StringToTime(date_part + " " + time_part);
  }

int UtcDayKey(datetime ts)
  {
   MqlDateTime dt;
   TimeToStruct(ts, dt);
   return dt.year * 10000 + dt.mon * 100 + dt.day;
  }

datetime UtcDayStart(datetime ts)
  {
   MqlDateTime dt;
   TimeToStruct(ts, dt);
   dt.hour = 0; dt.min = 0; dt.sec = 0;
   return StructToTime(dt);
  }

long ServerOffsetSec()
  {
   long raw = (long)TimeTradeServer() - (long)TimeGMT();
   return (long)MathRound((double)raw / 900.0) * 900;
  }

int ParseHHMM(string hhmm)
  {
   string parts[];
   if(StringSplit(hhmm, ':', parts) != 2) return -1;
   int h = (int)StringToInteger(parts[0]);
   int m = (int)StringToInteger(parts[1]);
   if(h < 0 || h > 23 || m < 0 || m > 59) return -1;
   return h * 60 + m;
  }

//+------------------------------------------------------------------+
//| Path & array helpers                                             |
//+------------------------------------------------------------------+
string RelPath(string sub)
  {
   return BridgeFolder + "\\" + sub;
  }

bool ArrayContains(string &arr[], string val)
  {
   int n = ArraySize(arr);
   for(int i = 0; i < n; i++)
      if(arr[i] == val) return true;
   return false;
  }

void ArrayAppendUnique(string &arr[], string val)
  {
   if(val == "" || ArrayContains(arr, val)) return;
   int n = ArraySize(arr);
   ArrayResize(arr, n + 1);
   arr[n] = val;
  }

void SortStrings(string &arr[])
  {
   int n = ArraySize(arr);
   for(int i = 1; i < n; i++)
     {
      string key = arr[i];
      int j = i - 1;
      while(j >= 0 && StringCompare(arr[j], key) > 0)
        {
         arr[j + 1] = arr[j];
         j--;
        }
      arr[j + 1] = key;
     }
  }

void ParseAllowedSymbols()
  {
   string raw[];
   int n = StringSplit(AllowedSymbols, ',', raw);
   ArrayResize(g_symbols, 0);
   for(int i = 0; i < n; i++)
     {
      string s = raw[i];
      StringTrimLeft(s);
      StringTrimRight(s);
      if(s == "") continue;
      if(SymbolSuffix != "" && StringFind(s, SymbolSuffix, StringLen(s) - StringLen(SymbolSuffix)) < 0)
         s = s + SymbolSuffix;
      ArrayAppendUnique(g_symbols, s);
     }
  }

bool IsSymbolAllowed(string sym)
  {
   return ArrayContains(g_symbols, sym);
  }

bool IsValidCommandId(string id)
  {
   int len = StringLen(id);
   if(len <= 0 || len > 64) return false;
   for(int i = 0; i < len; i++)
     {
      ushort ch = StringGetCharacter(id, i);
      bool ok = (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') ||
                (ch >= '0' && ch <= '9') || ch == '-' || ch == '_';
      if(!ok) return false;
     }
   return true;
  }

//+------------------------------------------------------------------+
//| Processed IDs & Deals persistence                                |
//+------------------------------------------------------------------+
void LoadProcessedIds()
  {
   ArrayResize(g_processed_ids, 0);
   int fh = FileOpen(RelPath("processed_ids.txt"), FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(fh == INVALID_HANDLE) return;
   while(!FileIsEnding(fh))
     {
      string line = FileReadString(fh);
      StringTrimLeft(line);
      StringTrimRight(line);
      if(line != "") ArrayAppendUnique(g_processed_ids, line);
     }
   FileClose(fh);
  }

void RecordProcessedId(string id)
  {
   if(ArrayContains(g_processed_ids, id)) return;
   ArrayAppendUnique(g_processed_ids, id);
   int fh = FileOpen(RelPath("processed_ids.txt"), FILE_READ | FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(fh == INVALID_HANDLE) return;
   FileSeek(fh, 0, SEEK_END);
   FileWriteString(fh, id + "\n");
   FileClose(fh);
  }

void LoadLoggedDeals()
  {
   ArrayResize(g_logged_deals, 0);
   int fh = FileOpen(RelPath("deals.txt"), FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(fh == INVALID_HANDLE) return;
   while(!FileIsEnding(fh))
     {
      string line = FileReadString(fh);
      StringTrimLeft(line);
      StringTrimRight(line);
      if(line == "") continue;
      string cols[];
      if(StringSplit(line, ',', cols) >= 1 && cols[0] != "")
         ArrayAppendUnique(g_logged_deals, cols[0]);
     }
   FileClose(fh);
  }

bool AppendDealIfNew(ulong deal_ticket)
  {
   if(deal_ticket == 0) return false;
   string dt_str = IntegerToString((long)deal_ticket);
   if(ArrayContains(g_logged_deals, dt_str)) return false;
   if(!HistoryDealSelect(deal_ticket)) return false;
   if(HistoryDealGetInteger(deal_ticket, DEAL_MAGIC) != MagicNumber) return false;

   long entry = HistoryDealGetInteger(deal_ticket, DEAL_ENTRY);
   if(entry != DEAL_ENTRY_IN && entry != DEAL_ENTRY_OUT && entry != DEAL_ENTRY_INOUT) return false;

   long   pos_id = HistoryDealGetInteger(deal_ticket, DEAL_POSITION_ID);
   datetime dtime = (datetime)(HistoryDealGetInteger(deal_ticket, DEAL_TIME) - ServerOffsetSec());
   string sym    = HistoryDealGetString(deal_ticket, DEAL_SYMBOL);
   long   dtype  = HistoryDealGetInteger(deal_ticket, DEAL_TYPE);
   string side   = (dtype == DEAL_TYPE_BUY) ? "buy" : "sell";
   double vol    = HistoryDealGetDouble(deal_ticket, DEAL_VOLUME);
   double price  = HistoryDealGetDouble(deal_ticket, DEAL_PRICE);
   double profit = HistoryDealGetDouble(deal_ticket, DEAL_PROFIT);
   double comm   = HistoryDealGetDouble(deal_ticket, DEAL_COMMISSION);
   double swap   = HistoryDealGetDouble(deal_ticket, DEAL_SWAP);
   int    digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
   if(digits <= 0) digits = 5;

   string row = StringFormat("%s,%I64d,%s,%s,%s,%.2f,%s,%.2f,%.2f,%.2f\n",
                             dt_str, pos_id, FormatUtcIso(dtime), sym, side, vol,
                             DoubleToString(price, digits), profit, comm, swap);

   int fh = FileOpen(RelPath("deals.txt"), FILE_READ | FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(fh == INVALID_HANDLE) return false;
   FileSeek(fh, 0, SEEK_END);
   FileWriteString(fh, row);
   FileClose(fh);
   ArrayAppendUnique(g_logged_deals, dt_str);
   return true;
  }

void SyncTodayHistoryDeals()
  {
   long offset = ServerOffsetSec();
   datetime from_srv = (datetime)((long)UtcDayStart(TimeGMT()) + offset);
   datetime to_srv   = TimeTradeServer() + 60;
   if(!HistorySelect(from_srv, to_srv)) return;
   int total = HistoryDealsTotal();
   ulong tickets[];
   ArrayResize(tickets, total);
   for(int i = 0; i < total; i++)
      tickets[i] = HistoryDealGetTicket(i);
   for(int i = 0; i < total; i++)
      AppendDealIfNew(tickets[i]);
  }

//+------------------------------------------------------------------+
//| Position & P&L helpers (MagicNumber only)                        |
//+------------------------------------------------------------------+
int CountOurPositions()
  {
   int count = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetInteger(POSITION_MAGIC) == MagicNumber) count++;
     }
   return count;
  }

double TodayTotalPnl()
  {
   double pnl = 0.0;
   long offset = ServerOffsetSec();
   datetime from_srv = (datetime)((long)UtcDayStart(TimeGMT()) + offset);
   datetime to_srv   = TimeTradeServer() + 60;
   if(HistorySelect(from_srv, to_srv))
     {
      int total = HistoryDealsTotal();
      for(int i = 0; i < total; i++)
        {
         ulong dt = HistoryDealGetTicket(i);
         if(HistoryDealGetInteger(dt, DEAL_MAGIC) != MagicNumber) continue;
         pnl += HistoryDealGetDouble(dt, DEAL_PROFIT)
              + HistoryDealGetDouble(dt, DEAL_COMMISSION)
              + HistoryDealGetDouble(dt, DEAL_SWAP);
        }
     }
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetInteger(POSITION_MAGIC) != MagicNumber) continue;
      pnl += PositionGetDouble(POSITION_PROFIT) + PositionGetDouble(POSITION_SWAP);
     }
   return pnl;
  }

int CloseAllOurPositions(string symbol_filter = "")
  {
   int closed = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetInteger(POSITION_MAGIC) != MagicNumber) continue;
      string sym = PositionGetString(POSITION_SYMBOL);
      if(symbol_filter != "" && sym != symbol_filter) continue;
      g_trade.SetTypeFillingBySymbol(sym);
      if(g_trade.PositionClose(ticket)) closed++;
     }
   return closed;
  }

bool IsStopFilePresent()
  {
   return FileIsExist(RelPath("STOP"), FILE_COMMON);
  }

//+------------------------------------------------------------------+
//| Write outbox/<id>.txt atomically                                 |
//+------------------------------------------------------------------+
void WriteResult(string id, string action, string sym, string status, uint retcode, ulong ticket, ulong deal_ticket,
                 double price, double vol, double sl, double tp, int digits, string msg)
  {
   Print("TraderSkillBridge: cmd ", id, " ", (action != "" ? action : "-"), " ",
         (sym != "" ? sym : "-"), " -> ", status, " ", msg);
   string tmp = RelPath("outbox\\" + id + ".tmp");
   string dst = RelPath("outbox\\" + id + ".txt");
   int fh = FileOpen(tmp, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(fh == INVALID_HANDLE) return;
   if(digits <= 0) digits = 5;
   FileWriteString(fh, "id=" + id + "\n");
   FileWriteString(fh, "status=" + status + "\n");
   FileWriteString(fh, "retcode=" + IntegerToString((long)retcode) + "\n");
   FileWriteString(fh, "ticket=" + IntegerToString((long)ticket) + "\n");
   FileWriteString(fh, "deal_ticket=" + IntegerToString((long)deal_ticket) + "\n");
   FileWriteString(fh, "price=" + DoubleToString(price, digits) + "\n");
   FileWriteString(fh, "volume=" + DoubleToString(vol, 2) + "\n");
   FileWriteString(fh, "sl=" + DoubleToString(sl, digits) + "\n");
   FileWriteString(fh, "tp=" + DoubleToString(tp, digits) + "\n");
   FileWriteString(fh, "time_utc=" + FormatUtcIso(TimeGMT()) + "\n");
   FileWriteString(fh, "message=" + msg + "\n");
   FileClose(fh);
   FileMove(tmp, FILE_COMMON, dst, FILE_COMMON | FILE_REWRITE);
  }

//+------------------------------------------------------------------+
//| Write status.txt atomically every 2 seconds                      |
//+------------------------------------------------------------------+
void WriteStatus()
  {
   string tmp = RelPath("status.tmp");
   string dst = RelPath("status.txt");
   int fh = FileOpen(tmp, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(fh == INVALID_HANDLE) return;

   int term_ok = (int)TerminalInfoInteger(TERMINAL_TRADE_ALLOWED);
   int ea_ok   = (int)MQLInfoInteger(MQL_TRADE_ALLOWED);
   int stopped = IsStopFilePresent() ? 1 : 0;

   FileWriteString(fh, "time_utc=" + FormatUtcIso(TimeGMT()) + "\n");
   FileWriteString(fh, "login=" + IntegerToString(AccountInfoInteger(ACCOUNT_LOGIN)) + "\n");
   FileWriteString(fh, "server=" + AccountInfoString(ACCOUNT_SERVER) + "\n");
   FileWriteString(fh, "trade_mode=" + TradeModeString() + "\n");
   FileWriteString(fh, "balance=" + DoubleToString(AccountInfoDouble(ACCOUNT_BALANCE), 2) + "\n");
   FileWriteString(fh, "equity=" + DoubleToString(AccountInfoDouble(ACCOUNT_EQUITY), 2) + "\n");
   FileWriteString(fh, "currency=" + AccountInfoString(ACCOUNT_CURRENCY) + "\n");
   FileWriteString(fh, "terminal_trade_allowed=" + IntegerToString(term_ok) + "\n");
   FileWriteString(fh, "ea_trade_allowed=" + IntegerToString(ea_ok) + "\n");
   FileWriteString(fh, "stopped=" + IntegerToString(stopped) + "\n");
   FileWriteString(fh, "flat_time_utc=" + FlatTimeUTC + "\n");
   FileWriteString(fh, "server_offset_sec=" + IntegerToString(ServerOffsetSec()) + "\n");
   FileWriteString(fh, "ea_version=" + EA_VERSION + "\n");

   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetInteger(POSITION_MAGIC) != MagicNumber) continue;
      string sym = PositionGetString(POSITION_SYMBOL);
      int digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
      if(digits <= 0) digits = 5;
      string side = (PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY) ? "buy" : "sell";
      string line = StringFormat("position=%I64u,%s,%s,%.2f,%s,%s,%s,%.2f\n",
                                 ticket, sym, side,
                                 PositionGetDouble(POSITION_VOLUME),
                                 DoubleToString(PositionGetDouble(POSITION_PRICE_OPEN), digits),
                                 DoubleToString(PositionGetDouble(POSITION_SL), digits),
                                 DoubleToString(PositionGetDouble(POSITION_TP), digits),
                                 PositionGetDouble(POSITION_PROFIT));
      FileWriteString(fh, line);
     }

   int nsym = ArraySize(g_symbols);
   for(int i = 0; i < nsym; i++)
     {
      string sym = g_symbols[i];
      MqlTick tick;
      if(!SymbolInfoTick(sym, tick)) continue;
      int digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
      if(digits <= 0) digits = 5;
      long spread = SymbolInfoInteger(sym, SYMBOL_SPREAD);
      string qline = StringFormat("quote=%s,%s,%s,%I64d\n",
                                  sym,
                                  DoubleToString(tick.bid, digits),
                                  DoubleToString(tick.ask, digits),
                                  spread);
      FileWriteString(fh, qline);
     }

   FileClose(fh);
   FileMove(tmp, FILE_COMMON, dst, FILE_COMMON | FILE_REWRITE);
  }

//+------------------------------------------------------------------+
//| Process one inbox/<id>.txt file                                  |
//+------------------------------------------------------------------+
void ProcessCommandFile(string filename)
  {
   string path = RelPath("inbox\\" + filename);
   ResetLastError();
   int fh = FileOpen(path, FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(fh == INVALID_HANDLE)
     {
      int err = GetLastError();
      Print("TraderSkillBridge: FileOpen failed for ", filename, ", error=", err);
      FolderCreate(RelPath("inbox\\bad"), FILE_COMMON);
      FileMove(path, FILE_COMMON, RelPath("inbox\\bad\\" + filename), FILE_COMMON | FILE_REWRITE);
      return;
     }

   string id = "", created_s = "", action = "", sym = "", side = "", comment = "";
   double vol = 0.0, sl = 0.0, tp = 0.0;
   int dev = 20;

   while(!FileIsEnding(fh))
     {
      string raw_line = FileReadString(fh);
      StringReplace(raw_line, "\r", "\n");
      string sublines[];
      int nsub = StringSplit(raw_line, '\n', sublines);
      for(int i = 0; i < nsub; i++)
        {
         string line = sublines[i];
         int eq = StringFind(line, "=");
         if(eq <= 0) continue;
         string k = StringSubstr(line, 0, eq);
         string v = StringSubstr(line, eq + 1);
         StringTrimLeft(k); StringTrimRight(k);
         StringTrimLeft(v); StringTrimRight(v);
         if(k == "id") id = v;
         else if(k == "created_utc") created_s = v;
         else if(k == "action") action = v;
         else if(k == "symbol") sym = v;
         else if(k == "side") side = v;
         else if(k == "volume") vol = StringToDouble(v);
         else if(k == "sl") sl = StringToDouble(v);
         else if(k == "tp") tp = StringToDouble(v);
         else if(k == "deviation_points") dev = (int)StringToInteger(v);
         else if(k == "comment") comment = v;
        }
     }
   FileClose(fh);

   if(!IsValidCommandId(id))
     {
      FolderCreate(RelPath("inbox\\bad"), FILE_COMMON);
      string bad_dst = RelPath("inbox\\bad\\" + filename);
      FileMove(path, FILE_COMMON, bad_dst, FILE_COMMON | FILE_REWRITE);
      Print("TraderSkillBridge: moved bad cmd file to inbox\\bad\\", filename, " (invalid or missing id)");
      return;
     }
   FileDelete(path, FILE_COMMON);

   if(ArrayContains(g_processed_ids, id))
     {
      Print("TraderSkillBridge: duplicate cmd ", id, " ignored");
      return;
     }
   RecordProcessedId(id);

   int digits = (sym != "") ? (int)SymbolInfoInteger(sym, SYMBOL_DIGITS) : 5;
   if(digits <= 0) digits = 5;

   datetime created_ts = ParseUtcIso(created_s);
   if(created_ts == 0 || (TimeGMT() - created_ts) > 10)
     {
      WriteResult(id, action, sym, "expired", 0, 0, 0, 0.0, vol, sl, tp, digits, "command older than 10s");
      return;
     }

   if(!IsDemoAccount())
     {
      WriteResult(id, action, sym, "rejected", 0, 0, 0, 0.0, vol, sl, tp, digits, "demo-only: non-demo account");
      return;
     }

   if(!TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) || !MQLInfoInteger(MQL_TRADE_ALLOWED))
     {
      WriteResult(id, action, sym, "rejected", 0, 0, 0, 0.0, vol, sl, tp, digits, "algorithmic trading disabled");
      return;
     }

   if(action == "close_all")
     {
      int n = CloseAllOurPositions();
      WriteResult(id, action, sym, "filled", TRADE_RETCODE_DONE, 0, 0, 0.0, 0.0, 0.0, 0.0, digits,
                  "closed " + IntegerToString(n) + " position(s)");
      return;
     }

   if(action == "close")
     {
      if(!IsSymbolAllowed(sym))
        {
         WriteResult(id, action, sym, "rejected", 0, 0, 0, 0.0, 0.0, 0.0, 0.0, digits, "symbol not allowed: " + sym);
         return;
        }
      int n = CloseAllOurPositions(sym);
      WriteResult(id, action, sym, "filled", TRADE_RETCODE_DONE, 0, 0, 0.0, 0.0, 0.0, 0.0, digits,
                  "closed " + IntegerToString(n) + " " + sym + " position(s)");
      return;
     }

   if(action != "open")
     {
      WriteResult(id, action, sym, "error", 0, 0, 0, 0.0, vol, sl, tp, digits, "unknown action: " + action);
      return;
     }

   if(IsStopFilePresent())
     {
      WriteResult(id, action, sym, "rejected", 0, 0, 0, 0.0, vol, sl, tp, digits, "STOP file active");
      return;
     }

   int today_key = UtcDayKey(TimeGMT());
   if(g_loss_halted_day == today_key)
     {
      WriteResult(id, action, sym, "rejected", 0, 0, 0, 0.0, vol, sl, tp, digits, "daily loss limit reached");
      return;
     }

   if(g_last_flat_day == today_key)
     {
      WriteResult(id, action, sym, "rejected", 0, 0, 0, 0.0, vol, sl, tp, digits, "past FlatTimeUTC");
      return;
     }

   if(!IsSymbolAllowed(sym))
     {
      WriteResult(id, action, sym, "rejected", 0, 0, 0, 0.0, vol, sl, tp, digits, "symbol not allowed: " + sym);
      return;
     }

   if(CountOurPositions() >= MaxPositions)
     {
      WriteResult(id, action, sym, "rejected", 0, 0, 0, 0.0, vol, sl, tp, digits, "MaxPositions reached");
      return;
     }

   if(sl <= 0.0 || tp <= 0.0)
     {
      WriteResult(id, action, sym, "rejected", 0, 0, 0, 0.0, vol, sl, tp, digits, "both sl and tp are required");
      return;
     }

   double vmin  = SymbolInfoDouble(sym, SYMBOL_VOLUME_MIN);
   double vmax  = SymbolInfoDouble(sym, SYMBOL_VOLUME_MAX);
   double vstep = SymbolInfoDouble(sym, SYMBOL_VOLUME_STEP);
   if(vstep <= 0.0) vstep = 0.01;
   double norm_vol = MathFloor(vol / vstep + 1e-9) * vstep;
   norm_vol = NormalizeDouble(norm_vol, 2);
   if(norm_vol < vmin || norm_vol > vmax || norm_vol > MaxVolume)
     {
      WriteResult(id, action, sym, "rejected", 0, 0, 0, 0.0, vol, sl, tp, digits, "volume outside limits");
      return;
     }

   MqlTick tick;
   if(!SymbolInfoTick(sym, tick))
     {
      WriteResult(id, action, sym, "error", 0, 0, 0, 0.0, norm_vol, sl, tp, digits, "no tick for " + sym);
      return;
     }

   double point = SymbolInfoDouble(sym, SYMBOL_POINT);
   int stops_lvl = (int)SymbolInfoInteger(sym, SYMBOL_TRADE_STOPS_LEVEL);
   double min_dist = stops_lvl * point;
   sl = NormalizeDouble(sl, digits);
   tp = NormalizeDouble(tp, digits);

   bool ok = false;
   g_trade.SetTypeFillingBySymbol(sym);
   g_trade.SetDeviationInPoints((ulong)MathMax(0, dev));

   if(side == "buy")
     {
      if(sl >= tick.ask - min_dist || tp <= tick.ask + min_dist)
        {
         WriteResult(id, action, sym, "rejected", 0, 0, 0, 0.0, norm_vol, sl, tp, digits, "invalid SL/TP side or stops level");
         return;
        }
      ok = g_trade.Buy(norm_vol, sym, 0.0, sl, tp, comment);
     }
   else if(side == "sell")
     {
      if(sl <= tick.bid + min_dist || tp >= tick.bid - min_dist)
        {
         WriteResult(id, action, sym, "rejected", 0, 0, 0, 0.0, norm_vol, sl, tp, digits, "invalid SL/TP side or stops level");
         return;
        }
      ok = g_trade.Sell(norm_vol, sym, 0.0, sl, tp, comment);
     }
   else
     {
      WriteResult(id, action, sym, "rejected", 0, 0, 0, 0.0, norm_vol, sl, tp, digits, "invalid side: " + side);
      return;
     }

   uint   ret  = g_trade.ResultRetcode();
   ulong  ord  = g_trade.ResultOrder();
   ulong  deal = g_trade.ResultDeal();
   double fpx  = g_trade.ResultPrice();
   double fvol = g_trade.ResultVolume();
   string msg  = g_trade.ResultRetcodeDescription();

   if(ok && (ret == TRADE_RETCODE_DONE || ret == TRADE_RETCODE_DONE_PARTIAL))
     {
      if(deal > 0 && (fpx <= 0.0 || fvol <= 0.0))
        {
         bool found = HistoryDealSelect(deal);
         if(!found)
           {
            long offset = ServerOffsetSec();
            datetime from_srv = (datetime)((long)UtcDayStart(TimeGMT()) + offset);
            datetime to_srv   = TimeTradeServer() + 60;
            if(HistorySelect(from_srv, to_srv))
              {
               int total = HistoryDealsTotal();
               for(int i = total - 1; i >= 0; i--)
                 {
                  if(HistoryDealGetTicket(i) == deal)
                    {
                     found = true;
                     break;
                    }
                 }
              }
           }
         if(found)
           {
            double dpx  = HistoryDealGetDouble(deal, DEAL_PRICE);
            double dvol = HistoryDealGetDouble(deal, DEAL_VOLUME);
            if(dpx > 0.0)  fpx = dpx;
            if(dvol > 0.0) fvol = dvol;
           }
        }
      string fill_msg = (fpx > 0.0) ? "ok" : "price pending";
      WriteResult(id, action, sym, "filled", ret, ord, deal, (fpx > 0.0 ? fpx : 0.0), fvol, sl, tp, digits, fill_msg);
     }
   else if(ret == TRADE_RETCODE_PLACED)
      WriteResult(id, action, sym, "placed", ret, ord, deal, fpx, fvol, sl, tp, digits, msg);
   else
      WriteResult(id, action, sym, "rejected", ret, ord, deal, fpx, fvol, sl, tp, digits, msg);
  }

//+------------------------------------------------------------------+
//| Expert initialization                                            |
//+------------------------------------------------------------------+
int OnInit()
  {
   if(!IsDemoAccount())
     {
      Print("TraderSkillBridge: DEMO ONLY. Refusing to run on non-demo account.");
      return INIT_FAILED;
     }

   g_flat_minutes = ParseHHMM(FlatTimeUTC);
   if(g_flat_minutes < 0)
     {
      Print("TraderSkillBridge: invalid FlatTimeUTC: ", FlatTimeUTC);
      return INIT_PARAMETERS_INCORRECT;
     }

   ParseAllowedSymbols();
   int nsym = ArraySize(g_symbols);
   for(int i = 0; i < nsym; i++)
     {
      if(!SymbolSelect(g_symbols[i], true))
         Print("TraderSkillBridge: symbol not found in Market Watch: ", g_symbols[i],
               " (check SymbolSuffix)");
     }
   FolderCreate(BridgeFolder, FILE_COMMON);
   FolderCreate(RelPath("inbox"), FILE_COMMON);
   FolderCreate(RelPath("inbox\\bad"), FILE_COMMON);
   FolderCreate(RelPath("outbox"), FILE_COMMON);

   g_trade.SetExpertMagicNumber(MagicNumber);
   g_trade.SetDeviationInPoints(20);

   LoadProcessedIds();
   LoadLoggedDeals();
   SyncTodayHistoryDeals();

   WriteStatus();
   EventSetTimer(2);
   return INIT_SUCCEEDED;
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
  }

//+------------------------------------------------------------------+
//| 2-second timer: safety guards, inbox scan, status heartbeat      |
//+------------------------------------------------------------------+
void OnTimer()
  {
   if(!IsDemoAccount())
     {
      WriteStatus();
      return;
     }

   if(IsStopFilePresent())
      CloseAllOurPositions();

   datetime now_utc = TimeGMT();
   int today_key = UtcDayKey(now_utc);
   MqlDateTime dt;
   TimeToStruct(now_utc, dt);
   int now_min = dt.hour * 60 + dt.min;

   if(g_flat_minutes >= 0 && now_min >= g_flat_minutes && g_last_flat_day != today_key)
     {
      CloseAllOurPositions();
      g_last_flat_day = today_key;
     }

   if(DailyLossLimit > 0.0 && g_loss_halted_day != today_key)
     {
      double pnl = TodayTotalPnl();
      if(pnl <= -DailyLossLimit)
        {
         Print("TraderSkillBridge: DailyLossLimit reached; today_pnl=", DoubleToString(pnl, 2));
         CloseAllOurPositions();
         g_loss_halted_day = today_key;
        }
     }

   string cmds[];
   string fname;
   ResetLastError();
   long search = FileFindFirst(RelPath("inbox\\*.txt"), fname, FILE_COMMON);
   if(search != INVALID_HANDLE)
     {
      do
        {
         ArrayAppendUnique(cmds, fname);
        }
      while(FileFindNext(search, fname));
      FileFindClose(search);
     }
   else
     {
      int err = GetLastError();
      // 5018 = ERR_NO_MORE_FILES, 5019 = ERR_FILE_NOT_EXIST
      if(err != 0 && err != 5018 && err != 5019 && (now_utc - g_last_find_err_log) >= 60)
        {
         Print("TraderSkillBridge: FileFindFirst(inbox\\*.txt) failed, error=", err);
         g_last_find_err_log = now_utc;
        }
     }
   int ncmd = ArraySize(cmds);
   if(ncmd > 1) SortStrings(cmds);
   for(int i = 0; i < ncmd; i++)
      ProcessCommandFile(cmds[i]);

   WriteStatus();
  }

//+------------------------------------------------------------------+
//| Record every deal for our MagicNumber into deals.txt             |
//+------------------------------------------------------------------+
void OnTradeTransaction(const MqlTradeTransaction &trans,
                        const MqlTradeRequest &request,
                        const MqlTradeResult &result)
  {
   if(!IsDemoAccount()) return;
   if(trans.type == TRADE_TRANSACTION_DEAL_ADD && trans.deal > 0)
     {
      if(AppendDealIfNew(trans.deal))
         Print("TraderSkillBridge: deal ", IntegerToString((long)trans.deal),
               " logged; today_pnl=", DoubleToString(TodayTotalPnl(), 2));
     }
  }
//+------------------------------------------------------------------+
