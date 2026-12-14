
import os
import datetime
import shutil

import configure

class Storage():
    def __init__(self):
        self.conf = configure.Conf()

    def rotate_storage_per_day_dir(self, day_path):
        dir_list = os.listdir(day_path)
        dir_num = len(dir_list)

        if dir_num > int(self.conf.storage_max_perday):
            sort_dir_list = sorted(dir_list)
            for dir in sort_dir_list:
                print(f"删除文件夹 '{dir}' ")
                full_dir_path = os.path.join(day_path, dir)
                shutil.rmtree(full_dir_path)
                dir_list.remove(dir)
                break

        if dir_num == 0:
            number = 0
        else:
            dir_list.sort(reverse=True)
            for dir in dir_list:
                number = int(dir)
                number+=1
                break
        
        storage_dir = os.path.join(day_path, str(number).zfill(3))
        if not os.path.exists(storage_dir):
            os.makedirs(storage_dir)
            print(f"文件夹 '{storage_dir}' 创建成功！")
        else:
            print(f"文件夹 '{storage_dir}' 已经存在。")
        
        return storage_dir


    def rotate_storage_dir(self):
        dir_list = os.listdir(self.conf.storage_image_path)
        dir_num = len(dir_list)

        if dir_num > int(self.conf.storage_max_day):
            sort_dir_list = sorted(dir_list)
            for dir in sort_dir_list:
                print(f"删除文件夹 '{dir}' ")
                full_dir_path = os.path.join(self.conf.storage_image_path, dir)
                shutil.rmtree(full_dir_path)
                break
        
        current_time = datetime.datetime.now()
        date_time = current_time.strftime('%Y-%m-%d')
        print(date_time)
        
        storage_dir = os.path.join(self.conf.storage_image_path, date_time)
        if not os.path.exists(storage_dir):
            os.makedirs(storage_dir)
            print(f"文件夹 '{storage_dir}' 创建成功！")
        else:
            print(f"文件夹 '{storage_dir}' 已经存在。")

        return self.rotate_storage_per_day_dir(storage_dir)

#d = rotate_storage_dir()
#print(f"存储文件夹 '{d}' ！")
