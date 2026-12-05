"""Portable entry point. Double-click DFO Reader.vbs for the bundled Python."""
from pathlib import Path
import os, sys, traceback, logging, argparse

APP_ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(APP_ROOT/'vendor'))
sys.path.insert(0,str(APP_ROOT))
DATA=Path(os.environ.get('LOCALAPPDATA',str(Path.home())))/'DFOReader'

def main():
    global DATA
    parser=argparse.ArgumentParser(description='DFO read-only character resource reader')
    parser.add_argument('--root',default=None)
    parser.add_argument('--runtime-dir',default=None,help=argparse.SUPPRESS)
    args=parser.parse_args()
    runtime_override=args.runtime_dir or os.environ.get('DFO_READER_RUNTIME_DIR')
    if runtime_override:DATA=Path(runtime_override)
    DATA.mkdir(parents=True,exist_ok=True)
    logging.basicConfig(filename=str(DATA/'reader.log'),level=logging.INFO,
                        format='%(asctime)s %(levelname)s %(message)s',encoding='utf-8')
    from PySide6.QtCore import Qt,QTimer,QSettings
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication,QMessageBox
    from dfo_reader.service import ReaderService
    from dfo_reader.ui import MainWindow
    from dfo_reader.resource_budget import ResourceBudget,ResourceBudgetError,STARTUP_HEADROOM
    app=QApplication(sys.argv[:1])
    app.setApplicationName('DFO Reader')
    app.setOrganizationName('DFOReader')
    app.setApplicationVersion('0.6.6')
    app.setWindowIcon(QIcon(str(APP_ROOT/'assets/app-pot.ico')))
    try:
        budget=ResourceBudget(args.runtime_dir,startup_headroom=STARTUP_HEADROOM)
    except ResourceBudgetError as exc:
        logging.warning('Reader startup declined: %s',exc)
        if os.environ.get('QT_QPA_PLATFORM')!='offscreen':
            QMessageBox.information(None,'DFO Reader',str(exc))
        return 2
    service=None
    try:
        service=ReaderService(resource_budget=budget)
        settings=QSettings(str(DATA/'viewer.ini'),QSettings.IniFormat) if runtime_override else None
        window=MainWindow(service,root=args.root,settings=settings)
        window.setWindowIcon(app.windowIcon())
        window.show()
        QTimer.singleShot(0,budget.finish_startup)
        logging.info('Application opened from %s; managed runtime %s',APP_ROOT,budget.runtime_dir)
        return app.exec()
    finally:
        if service is not None:service.close()
        budget.close()

if __name__=='__main__':
    try:
        sys.exit(main())
    except Exception:
        detail=traceback.format_exc()
        logging.error(detail)
        if sys.stderr:sys.stderr.write(detail)
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None,
                'DFO 讀取器無法啟動。請使用同一資料夾內的 DFO Reader.vbs。\n\n'
                '錯誤紀錄：'+str(DATA/'reader.log')+'\n\n'+detail[-1500:],
                'DFO 讀取器',0x10)
        except Exception:pass
        sys.exit(1)
